"""OpenCode Go as a built-in provider.

Covers the three pieces that make it first-class, and the migration that leaves exactly
ONE provider (the built-in ``opencode_go``) where the generic custom bucket used to hold
an OpenCode Go endpoint:

  1. catalog preset + endpoint recognition;
  2. per-request ``x-opencode-session`` (stable per conversation, fresh for background
     calls, never sent to another endpoint) and our own User-Agent;
  3. moving a stored custom OpenCode Go entry into the built-in key, rewriting every
     stored model reference with it.
"""

from __future__ import annotations

import openai
import pytest
from fastapi.testclient import TestClient

import backend.api.models as models_api
import backend.core.config as config
import backend.db.model_config_store as store_mod
from backend.ai.models.openai_provider import OpenAIProvider
from backend.core.chat_session import clear_session_id, set_session_id
from backend.core.opencode_go import (
    OPENCODE_GO_BASE_URL,
    is_opencode_go_endpoint,
    opencode_go_session_id,
    opencode_go_user_agent,
)

GO_URL = OPENCODE_GO_BASE_URL


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)


class _Completions:
    """Records every chat.completions.create call; returns a stream or a full response."""

    def __init__(self, chunks=None, response=None):
        self.calls: list[dict] = []
        self._chunks = chunks
        self._response = response

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._chunks is not None:
            return _FakeStream(self._chunks)
        return self._response


def _provider(base_url: str, completions: _Completions) -> OpenAIProvider:
    p = OpenAIProvider(base_url=base_url, api_key="oc_sk_test")
    p._client = _Obj(chat=_Obj(completions=completions))
    return p


def _ok_stream() -> list:
    return [
        _Obj(
            choices=[
                _Obj(
                    delta=_Obj(content="OK", reasoning=None, tool_calls=None), finish_reason="stop"
                )
            ],
            usage=None,
        )
    ]


def _ok_response() -> _Obj:
    return _Obj(
        choices=[_Obj(message=_Obj(content="OK", reasoning=None), finish_reason="stop")],
        usage=_Obj(
            prompt_tokens=5, completion_tokens=2, prompt_tokens_details=_Obj(cached_tokens=0)
        ),
    )


@pytest.fixture(autouse=True)
def _clean_session():
    clear_session_id()
    yield
    clear_session_id()


# ── catalog / endpoint recognition ───────────────────────────────────────────────


def test_catalog_offers_opencode_go_as_one_builtin_preset():
    entry = next(e for e in store_mod.PROVIDER_CATALOG if e["key"] == "opencode_go")
    assert entry["label"] == "OpenCode Go"
    assert entry["transport"] == "openai_compatible"
    assert entry["base_url"] == GO_URL
    assert entry["needs_api_key"] is True
    assert entry["editable_base_url"] is False
    assert "deepseek-v4.1-flash" in entry["model_hints"]
    assert all(e["key"] != "opencode" for e in store_mod.PROVIDER_CATALOG)
    assert store_mod._infer_provider_key("openai_compatible", GO_URL) == "opencode_go"


@pytest.mark.parametrize(
    "url,expected",
    [
        (GO_URL, True),
        ("https://opencode.ai/inference/go/openai/v1/", True),
        ("https://opencode.ai/zen/go/openai/v1", True),
        ("https://opencode.ai/zen/go/v1", True),
        ("https://opencode.ai/inference/openai/v1", False),  # pay-as-you-go Console
        ("https://api.openai.com/v1", False),
        ("https://opencode.ai.evil.example/inference/go/openai/v1", False),
        ("http://opencode.ai/inference/go/openai/v1", True),
        ("", False),
    ],
)
def test_only_the_go_gateway_is_recognised(url, expected):
    assert is_opencode_go_endpoint(url) is expected


# ── headers ─────────────────────────────────────────────────────────────────────


def test_client_is_built_with_our_own_user_agent_for_go(monkeypatch):
    captured = {}

    class _FakeAsyncOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(openai, "AsyncOpenAI", _FakeAsyncOpenAI)
    OpenAIProvider(base_url=GO_URL, api_key="oc_sk_test")._get_client()
    ua = captured["default_headers"]["User-Agent"]
    assert ua == opencode_go_user_agent()
    assert ua.startswith("Open-Net-Worth/")


def test_other_endpoints_get_no_opencode_headers(monkeypatch):
    captured = {}

    class _FakeAsyncOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(openai, "AsyncOpenAI", _FakeAsyncOpenAI)
    p = OpenAIProvider(base_url="https://api.openai.com/v1", api_key="oc_sk_test")
    p._get_client()
    assert "default_headers" not in captured
    assert p._request_headers() == {}


async def test_stream_chat_sends_stable_session_per_conversation(db_isolated):
    set_session_id("conversation-A")
    first, second = _Completions(_ok_stream()), _Completions(_ok_stream())
    for comp in (first, second):
        async for _ in _provider(GO_URL, comp).stream_chat([], [], "", "deepseek-v4.1-flash"):
            pass
    session_a = first.calls[0]["extra_headers"]["x-opencode-session"]
    assert session_a.startswith("ses_")
    assert first.calls[0]["extra_headers"] == second.calls[0]["extra_headers"]

    set_session_id("conversation-B")
    other = _Completions(_ok_stream())
    async for _ in _provider(GO_URL, other).stream_chat([], [], "", "deepseek-v4.1-flash"):
        pass
    assert other.calls[0]["extra_headers"]["x-opencode-session"] != session_a


async def test_stream_chat_without_a_conversation_uses_a_fresh_session(db_isolated):
    first, second = _Completions(_ok_stream()), _Completions(_ok_stream())
    for comp in (first, second):
        async for _ in _provider(GO_URL, comp).stream_chat([], [], "", "deepseek-v4.1-flash"):
            pass
    sid_a = first.calls[0]["extra_headers"]["x-opencode-session"]
    sid_b = second.calls[0]["extra_headers"]["x-opencode-session"]
    assert sid_a != sid_b
    assert sid_a.startswith("ses_") and sid_b.startswith("ses_")


async def test_complete_sends_the_session_header_too(db_isolated):
    set_session_id("conversation-A")
    comp = _Completions(response=_ok_response())
    out = await _provider(GO_URL, comp).complete("hi", model="deepseek-v4.1-flash", max_tokens=8)
    assert out == "OK"
    expected = opencode_go_session_id("conversation-A")
    assert comp.calls[0]["extra_headers"]["x-opencode-session"] == expected


async def test_other_endpoint_gets_no_session_header(db_isolated):
    set_session_id("conversation-A")
    comp = _Completions(_ok_stream())
    async for _ in _provider("https://api.openai.com/v1", comp).stream_chat([], [], "", "gpt-5"):
        pass
    assert "extra_headers" not in comp.calls[0]


def test_session_id_is_a_stable_safe_ascii_token():
    token = opencode_go_session_id("会话/with spaces\nand newline")
    assert token == opencode_go_session_id("会话/with spaces\nand newline")
    assert token.isascii() and token.startswith("ses_") and "\n" not in token
    assert opencode_go_session_id("a") != opencode_go_session_id("b")


# ── migration: one built-in provider, no custom twin ─────────────────────────────


def _old_custom_config() -> dict:
    return {
        "providers": {
            "custom": {
                "api_key": "oc_sk_saved",
                "base_url": GO_URL,
                "model": "deepseek-v4.1-flash",
                "label": "openCode",
                "key_status": "valid",
                "enabled": True,
            }
        },
        "default_model": "custom:deepseek-v4.1-flash",
        "task_models": {"memory": "custom:deepseek-v4.1-flash", "intel": "openai:gpt-5"},
        "vision": {"custom:deepseek-flash": {"supports": True, "source": "user"}},
    }


def test_migration_moves_custom_go_entry_to_builtin_and_rewrites_refs():
    raw = _old_custom_config()
    out = store_mod._migrate_opencode_go(raw)
    assert list(out["providers"]) == ["opencode_go"]
    creds = out["providers"]["opencode_go"]
    assert creds["api_key"] == "oc_sk_saved"
    assert creds["base_url"] == GO_URL
    assert creds["model"] == "deepseek-v4.1-flash"
    assert "label" not in creds and creds["key_status"] == "valid"
    assert out["default_model"] == "opencode_go:deepseek-v4.1-flash"
    assert out["task_models"] == {
        "memory": "opencode_go:deepseek-v4.1-flash",
        "intel": "openai:gpt-5",
    }
    assert out["vision"] == {"opencode_go:deepseek-flash": {"supports": True, "source": "user"}}
    assert store_mod._migrate_opencode_go(out) is out  # idempotent


def test_migration_leaves_other_custom_endpoints_alone():
    raw = {
        "providers": {"custom": {"api_key": "k", "base_url": "https://api.deepseek.com/v1"}},
        "default_model": "custom:deepseek-chat",
    }
    assert store_mod._migrate_opencode_go(raw) is raw


def test_migration_merges_into_an_existing_builtin_entry_and_handles_custom_ids():
    raw = {
        "providers": {
            "opencode_go": {"api_key": "oc_sk_new", "enabled": False},
            "custom_ab12cd34": {
                "api_key": "oc_sk_old",
                "base_url": "https://opencode.ai/zen/go/v1",
            },
            "custom_other": {"api_key": "other", "base_url": "https://api.deepseek.com/v1"},
        },
        "default_model": "custom_ab12cd34:glm-5.3",
        "vision": {
            "opencode_go:glm-5.3": {"supports": False, "source": "user"},
            "custom_ab12cd34:glm-5.3": {"supports": True, "source": "user"},
        },
    }
    out = store_mod._migrate_opencode_go(raw)
    assert set(out["providers"]) == {"opencode_go", "custom_other"}
    assert out["providers"]["opencode_go"]["api_key"] == "oc_sk_new"
    assert out["providers"]["opencode_go"]["enabled"] is False
    assert out["default_model"] == "opencode_go:glm-5.3"
    # The existing built-in entry wins over the remapped legacy key.
    assert out["vision"]["opencode_go:glm-5.3"] == {"supports": False, "source": "user"}


def test_store_read_migrates_the_row_and_resolves_the_builtin(db_isolated, monkeypatch):
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    store = store_mod.ModelConfigStore()
    store.save(_old_custom_config())

    resolved = store.resolved()
    assert resolved["provider_key"] == "opencode_go"
    assert resolved["provider"] == "openai_compatible"
    assert resolved["base_url"] == GO_URL
    assert resolved["api_key"] == "oc_sk_saved"
    assert resolved["model"] == "deepseek-v4.1-flash"

    assert set(store.providers_public()) == {"opencode_go"}
    assert store.public()["default_model"] == "opencode_go:deepseek-v4.1-flash"
    persisted = store.get()  # the raw stored row, after the lazy migration re-saved it
    assert "custom" not in persisted["providers"]
    assert persisted["default_model"] == "opencode_go:deepseek-v4.1-flash"


# ── picker: Go's non-chat rows never become selectable models ─────────────────────


def _go_payload() -> dict:
    return {
        "data": [
            {
                "id": "deepseek-v4.1-flash",
                "type": "chat",
                "capabilities": {"tools": {"supported": True}, "reasoning": {"supported": True}},
                "modalities": {"input": ["text", "image/jpeg"], "output": ["text"]},
            },
            {
                "id": "jev-1.16",
                "type": "decision",
                "capabilities": {"tools": {"supported": False}},
            },
            {
                "id": "text-embedding-3-small",
                "type": "embedding",
                "capabilities": {"tools": {"supported": False}},
                "modalities": {"input": ["text"], "output": ["embedding"]},
            },
            {
                "id": "no-tools",
                "type": "chat",
                "capabilities": {"tools": {"supported": False}},
                "modalities": {"input": ["text"], "output": ["text"]},
            },
        ]
    }


class _FakeResp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


@pytest.fixture
def cfg_env(tmp_path, monkeypatch, db_isolated):
    monkeypatch.setattr(models_api, "MODELS_CACHE_JSON", tmp_path / "models_cache.json")
    for key in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "AI_PROVIDER",
        "AI_MODEL",
        "ONW_TEST_DEFAULT_MODEL",
        "AUTH_DISABLED",
        "AUTH_PASSWORD",
        "AUTH_API_TOKEN",
        "AUTH_SESSION_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    store_mod.ModelConfigStore().update({"provider": "anthropic", "model": "test-model"})
    config._settings = None
    yield monkeypatch
    config._settings = None


def _api_client() -> TestClient:
    from fastapi import Depends, FastAPI

    from backend.api._deps import require_auth
    from backend.api.models import router as models_router

    app = FastAPI(dependencies=[Depends(require_auth)])
    app.include_router(models_router)
    return TestClient(app)


def test_go_models_live_list_filters_non_chat_and_reads_declared_vision(cfg_env):
    calls: list[dict] = []

    def fake_get(url, **kwargs):
        calls.append({"url": url, "headers": kwargs.get("headers", {})})
        return _FakeResp(_go_payload())

    cfg_env.setattr(models_api.httpx, "get", fake_get)
    client = _api_client()

    saved = client.put("/api/model-config/providers/opencode_go", json={"api_key": "oc_sk_test"})
    assert saved.status_code == 200
    saved_body = saved.json()
    assert saved_body["key_status"] == "valid"
    assert saved_body["models"] == ["deepseek-v4.1-flash"]
    assert set(saved_body["configured_providers"]) == {"opencode_go"}

    assert (
        client.put(
            "/api/model-config", json={"default_model": "opencode_go:deepseek-v4.1-flash"}
        ).status_code
        == 200
    )

    body = client.get("/api/models?all=1").json()
    rows = {m["id"]: m for m in body["models"]}
    assert body["source"] == "live"
    assert list(rows) == ["deepseek-v4.1-flash"]
    assert rows["deepseek-v4.1-flash"]["provider_key"] == "opencode_go"
    assert rows["deepseek-v4.1-flash"]["provider_label"] == "OpenCode Go"
    assert rows["deepseek-v4.1-flash"]["vision"] is True
    assert calls[0] == {
        "url": "https://opencode.ai/inference/go/openai/v1/models",
        "headers": {"Authorization": "Bearer oc_sk_test"},
    }
