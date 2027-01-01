"""OpenCode Go cost basis: list-price VALUE of plan-included usage, not cash.

Go's usage block reports ``cost=0`` inside the subscription allowance (nothing charged to
the balance) and the real value separately in ``opencode.list_cost``; ``opencode.allowance``
is how much of the plan's monthly limit it used. These tests pin the full path:
usage block → provider event/record → assistant turn → cost log → rehydrated chip.
"""

from __future__ import annotations

import pytest

import backend.ai.assistant as assistant
import backend.ai.cost_tracker as cost_tracker
import backend.ai.live_sessions as live_sessions
import backend.ai.pending_injection as pending_injection
import backend.ai.turns as turns
import backend.services.profile as profile_service
from backend.ai.models.openai_provider import OpenAIProvider
from backend.core.opencode_go import OPENCODE_GO_BASE_URL

GO_URL = OPENCODE_GO_BASE_URL
LIST_COST = 0.00001065
ALLOWANCE = 0.00000639


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _go_usage(**over) -> _Obj:
    usage = _Obj(
        prompt_tokens=35,
        completion_tokens=9,
        prompt_tokens_details=_Obj(cached_tokens=0),
        cost=0,
        opencode={
            "billing_source": "go",
            "list_cost": LIST_COST,
            "allowance": ALLOWANCE,
            "tokens": {"input": 35, "output": 9, "reasoning": 6, "cache_read": 0},
        },
    )
    usage.__dict__.update(over)
    return usage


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
    def __init__(self, chunks=None, response=None):
        self.calls: list[dict] = []
        self._chunks = chunks
        self._response = response

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._chunks is not None:
            return _FakeStream(self._chunks)
        return self._response


def _provider(completions: _Completions) -> OpenAIProvider:
    p = OpenAIProvider(base_url=GO_URL, api_key="oc_sk_test")
    p._client = _Obj(chat=_Obj(completions=completions))
    return p


def _stream_chunks(usage: _Obj) -> list:
    return [
        _Obj(
            choices=[
                _Obj(
                    delta=_Obj(content="OK", reasoning=None, tool_calls=None), finish_reason="stop"
                )
            ],
            usage=None,
        ),
        _Obj(choices=[], usage=usage),
    ]


# ── usage normalization ──────────────────────────────────────────────────────────


def test_go_plan_is_recorded_at_list_cost_with_coverage_facts():
    d = OpenAIProvider._usage_cost_details(_go_usage())
    assert d["cost_usd"] == pytest.approx(LIST_COST)
    assert d["cost_basis"] == "plan_included"
    assert d["billing_source"] == "go"
    assert d["allowance_usd"] == pytest.approx(ALLOWANCE)
    # _reported_cost is what the rest of the adapter still reads; it follows the same rule.
    assert OpenAIProvider._reported_cost(_go_usage()) == pytest.approx(LIST_COST)


def test_go_plus_is_also_plan_included():
    usage = _go_usage(opencode={"billing_source": "go-plus", "list_cost": 0.02, "allowance": 0.01})
    d = OpenAIProvider._usage_cost_details(usage)
    assert d["cost_basis"] == "plan_included"
    assert d["cost_usd"] == pytest.approx(0.02)


def test_go_overage_charged_to_balance_stays_metered():
    """Beyond the allowance Go charges the balance: that usage.cost is real money."""
    usage = _go_usage(
        cost=0.03,
        opencode={"billing_source": "balance", "list_cost": 0.04, "allowance": 0},
    )
    d = OpenAIProvider._usage_cost_details(usage)
    assert d["cost_usd"] == pytest.approx(0.03)
    assert d["cost_basis"] is None
    assert d["billing_source"] == "balance"
    assert d["allowance_usd"] == 0.0


def test_free_model_is_not_labelled_plan_included():
    usage = _go_usage(cost=0, opencode={"billing_source": "free", "list_cost": 0, "allowance": 0})
    d = OpenAIProvider._usage_cost_details(usage)
    assert d["cost_usd"] == 0.0
    assert d["cost_basis"] is None
    assert d["billing_source"] == "free"


def test_other_providers_keep_usage_cost_behaviour():
    d = OpenAIProvider._usage_cost_details(_Obj(cost=0.00412))
    assert d["cost_usd"] == pytest.approx(0.00412)
    assert d["cost_basis"] is None
    assert d["billing_source"] is None
    assert d["allowance_usd"] is None


# ── stream_chat event / complete record ──────────────────────────────────────────


async def test_stream_chat_usage_event_carries_go_coverage_fields():
    comp = _Completions(_stream_chunks(_go_usage()))
    events = [ev async for ev in _provider(comp).stream_chat([], [], "", "deepseek-v4.1-flash")]
    usage = next(e for e in events if e["type"] == "usage")
    assert usage["cost_usd"] == pytest.approx(LIST_COST)
    assert usage["cost_basis"] == "plan_included"
    assert usage["billing_source"] == "go"
    assert usage["allowance_usd"] == pytest.approx(ALLOWANCE)
    assert usage["cost_reported"] is True


async def test_complete_records_list_cost_and_coverage(monkeypatch):
    captured = {}

    def fake_record(*a, **kw):
        captured.update(kw)
        return kw.get("cost_usd")

    monkeypatch.setattr(cost_tracker, "record", fake_record)
    response = _Obj(
        choices=[_Obj(message=_Obj(content="OK", reasoning=None), finish_reason="stop")],
        usage=_go_usage(),
    )
    out = await _provider(_Completions(response=response)).complete(
        "hi", model="deepseek-v4.1-flash", max_tokens=8
    )
    assert out == "OK"
    assert captured["cost_usd"] == pytest.approx(LIST_COST)
    assert captured["cost_basis"] == "plan_included"
    assert captured["billing_source"] == "go"
    assert captured["allowance_usd"] == pytest.approx(ALLOWANCE)


async def test_stream_complete_records_list_cost_and_coverage(monkeypatch):
    captured = {}

    def fake_record(*a, **kw):
        captured.update(kw)
        return kw.get("cost_usd")

    monkeypatch.setattr(cost_tracker, "record", fake_record)
    comp = _Completions(_stream_chunks(_go_usage()))
    async for _ in _provider(comp).stream_complete("hi", model="deepseek-v4.1-flash"):
        pass
    assert captured["cost_usd"] == pytest.approx(LIST_COST)
    assert captured["cost_basis"] == "plan_included"
    assert captured["billing_source"] == "go"
    assert captured["allowance_usd"] == pytest.approx(ALLOWANCE)


# ── assistant turn: aggregated usage + persisted row + rehydrated chip ────────────


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr("backend.ai.conversation.build_system_prompt", lambda **_kwargs: "SYS")
    monkeypatch.setattr(assistant, "_active_tools", lambda: list(assistant.TOOL_SCHEMAS))
    monkeypatch.setattr(assistant, "upsert_session_meta", lambda *a, **k: None)
    monkeypatch.setattr(profile_service, "read_profile", lambda: {"chat_multi_turn_enabled": False})
    live_sessions._reset_for_tests()
    pending_injection._reset_for_tests()
    turns.set_inline_for_tests(False)


class _GoStreamingProvider:
    async def stream_chat(self, *a, **kw):
        yield {"type": "text_delta", "text": "answer"}
        yield {
            "type": "usage",
            "input_tokens": 35,
            "output_tokens": 9,
            "cost_usd": LIST_COST,
            "cost_reported": True,
            "cost_basis": "plan_included",
            "billing_source": "go",
            "allowance_usd": ALLOWANCE,
            "model": "deepseek-v4.1-flash",
        }
        yield {"type": "done", "stop_reason": "end_turn"}


async def test_assistant_turn_aggregates_and_records_go_coverage(monkeypatch, db_isolated):
    monkeypatch.setattr(assistant, "get_provider", lambda *a, **k: _GoStreamingProvider())
    sid = "test-go-cost-turn"
    assistant.SESSIONS.pop(sid, None)
    assistant._SESSION_LOCKS.pop(sid, None)
    events = []
    try:
        async for ev in assistant.run(sid, [{"role": "user", "content": "hi"}], "s"):
            events.append(ev)
    finally:
        assistant.SESSIONS.pop(sid, None)
        assistant._SESSION_LOCKS.pop(sid, None)

    usage = next(e["usage"] for e in events if e.get("type") == "turn_done")
    assert usage["cost_usd"] == pytest.approx(LIST_COST)
    assert usage["cost_basis"] == "plan_included"
    assert usage["billing_source"] == "go"
    assert usage["allowance_usd"] == pytest.approx(ALLOWANCE)

    from backend.db.cost_log_store import CostLogStore

    rows = CostLogStore().all()
    assert len(rows) == 1
    row = rows[0]
    assert row["cost_usd"] == pytest.approx(LIST_COST)
    assert row["cost_basis"] == "plan_included"
    assert row["billing_source"] == "go"
    assert row["allowance_usd"] == pytest.approx(ALLOWANCE)

    # Rehydrated cost chip reads its facts back from the saved row.
    chip = assistant._usage_from_cost_row(row)
    assert chip["cost_basis"] == "plan_included"
    assert chip["billing_source"] == "go"
    assert chip["allowance_usd"] == pytest.approx(ALLOWANCE)


def test_usage_from_cost_row_omits_missing_go_fields_as_none():
    chip = assistant._usage_from_cost_row({"cost_usd": 0.01, "model": "m"})
    assert chip["cost_basis"] is None
    assert chip["billing_source"] is None
    assert chip["allowance_usd"] is None
