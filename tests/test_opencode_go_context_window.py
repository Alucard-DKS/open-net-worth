"""OpenCode Go context windows are learned from its live /models catalog.

Go returns each row's ``limit.context`` (1,000,000 today). The size-based compaction
window reads the learned value first, so a new or re-sized Go model is picked up without
a code change; known current models keep a pinned fallback for a fresh install, and
unseen ids still fall through to the existing 200K fallback.
"""

from __future__ import annotations

import backend.ai.assistant as assistant
from backend.ai import context_window as cw
from backend.core.opencode_go import (
    OPENCODE_GO_BASE_URL,
    OPENCODE_GO_CONTEXT_WINDOWS,
    OPENCODE_GO_PROVIDER_KEY,
)
from backend.db.model_config_store import ModelConfigStore
from backend.services import model_context_capability as caps

GO_URL = OPENCODE_GO_BASE_URL


class _MemoryStore:
    def __init__(self, rows: dict | None = None):
        self.rows = dict(rows or {})
        self.writes = 0

    def context_windows(self) -> dict:
        return dict(self.rows)

    def set_context_windows(self, rows: dict) -> None:
        self.rows = dict(rows)
        self.writes += 1


class _FakeResp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_record_persists_declared_windows_and_skips_invalid_or_unchanged():
    store = _MemoryStore()
    caps.record_declared_context_windows(
        OPENCODE_GO_PROVIDER_KEY,
        {"go-next": 2_000_000, "bad-zero": 0, "bad-str": "1M", "bad-bool": True},
        store=store,
    )
    assert store.rows == {"opencode_go:go-next": {"tokens": 2_000_000, "source": "declared"}}
    assert store.writes == 1

    caps.record_declared_context_windows(
        OPENCODE_GO_PROVIDER_KEY, {"go-next": 2_000_000}, store=store
    )
    assert store.writes == 1, "an unchanged live value must not rewrite the config"

    caps.record_declared_context_windows(
        OPENCODE_GO_PROVIDER_KEY, {"go-next": 3_000_000}, store=store
    )
    assert store.rows["opencode_go:go-next"] == {"tokens": 3_000_000, "source": "declared"}
    assert store.writes == 2


def test_declared_window_prefers_live_value_then_pinned_fallback():
    store = _MemoryStore(
        {
            "opencode_go:deepseek-v4.1-flash": {"tokens": 750_000, "source": "declared"},
            "opencode_go:go-next": {"tokens": 2_000_000, "source": "declared"},
            "opencode_go:minimax-m4": {"tokens": 1_000_000, "source": "declared"},
        }
    )
    assert caps.declared_context_window("deepseek-v4.1-flash", GO_URL, store=store) == 750_000
    assert caps.declared_context_window("go-next", GO_URL, store=store) == 2_000_000
    assert caps.declared_context_window("minimax-m4", GO_URL, store=store) == 1_000_000
    assert (
        caps.declared_context_window("go-next", "https://opencode.ai/zen/go/v1", store=store)
        == 2_000_000
    )
    assert caps.declared_context_window("unseen-model", GO_URL, store=store) is None

    empty = _MemoryStore()
    assert "minimax-m4" not in OPENCODE_GO_CONTEXT_WINDOWS
    for model in OPENCODE_GO_CONTEXT_WINDOWS:
        assert caps.declared_context_window(model, GO_URL, store=empty) == 1_000_000
    assert caps.declared_context_window("minimax-m4", GO_URL, store=empty) is None
    assert caps.declared_context_window("unseen-model", GO_URL, store=empty) is None
    assert (
        caps.declared_context_window(
            "deepseek-v4.1-flash", "https://api.deepseek.com/v1", store=store
        )
        is None
    )


def test_go_catalog_learns_limit_context_and_new_models(db_isolated, monkeypatch, tmp_path):
    import backend.api.models as models_api

    monkeypatch.setattr(models_api, "MODELS_CACHE_JSON", tmp_path / "models_cache.json")
    monkeypatch.setattr(models_api, "_assert_endpoint_allowed", lambda _url: None)
    payload = {
        "data": [
            {
                "id": "deepseek-v4.1-flash",
                "type": "chat",
                "capabilities": {"tools": {"supported": True}},
                "modalities": {"input": ["text", "image/jpeg"], "output": ["text"]},
                "limit": {"context": 750_000, "output": 384_000},
            },
            {
                "id": "go-next",
                "type": "chat",
                "capabilities": {"tools": {"supported": True}},
                "modalities": {"input": ["text"], "output": ["text"]},
                "limit": {"context": 1_500_000, "output": 100_000},
            },
            {
                "id": "go-no-limit",
                "type": "chat",
                "capabilities": {"tools": {"supported": True}},
                "modalities": {"input": ["text"], "output": ["text"]},
            },
            {"id": "go-embed", "type": "embedding", "limit": {"context": 123}},
        ]
    }
    monkeypatch.setattr(models_api.httpx, "get", lambda _url, **_kw: _FakeResp(payload))

    rows = models_api._fetch_openai_models(GO_URL, "oc_sk_test")
    by_id = {row["id"]: row for row in rows}
    assert by_id["deepseek-v4.1-flash"]["context_window"] == 750_000
    assert by_id["go-next"]["context_window"] == 1_500_000
    assert "context_window" not in by_id["go-no-limit"]
    assert "go-embed" not in by_id

    stored = ModelConfigStore().context_windows()
    assert stored["opencode_go:deepseek-v4.1-flash"]["tokens"] == 750_000
    assert stored["opencode_go:go-next"]["tokens"] == 1_500_000
    assert "opencode_go:go-no-limit" not in stored
    assert caps.declared_context_window("go-next", GO_URL) == 1_500_000
    assert caps.declared_context_window("deepseek-v4.1-flash", GO_URL) == 750_000


def test_last_measured_prompt_uses_the_learned_go_window_and_design_caps(db_isolated, monkeypatch):
    from backend.services import cost as cost_service

    ModelConfigStore().set_context_windows(
        {"opencode_go:go-next": {"tokens": 2_000_000, "source": "declared"}}
    )
    rows: list[dict] = []
    monkeypatch.setattr(cost_service, "session_chat_records", lambda _sid: rows)

    rows[:] = [{"model": "go-next", "peak_prompt_tokens": 150_408}]
    measured, window = assistant._last_measured_prompt("s-test", "go-next", GO_URL)
    assert (measured, window) == (150_408, 2_000_000)
    budget = cw.budget_for(window)
    assert (budget.trigger, budget.target) == (160_000, 90_000)

    rows[:] = [{"model": "deepseek-v4.1-flash", "peak_prompt_tokens": 150_408}]
    measured, window = assistant._last_measured_prompt("s-test", "deepseek-v4.1-flash", GO_URL)
    assert (measured, window) == (150_408, 1_000_000)
    budget = cw.budget_for(window)
    assert (budget.trigger, budget.target) == (160_000, 90_000)


def test_legacy_message_mode_window_lookup_is_untouched():
    """The flag-off path and the skill-catalog budget keep the vendored/fallback result."""
    from backend.ai.models.price_map import max_input_tokens

    assert max_input_tokens("deepseek-v4.1-flash", GO_URL) == 200_000
