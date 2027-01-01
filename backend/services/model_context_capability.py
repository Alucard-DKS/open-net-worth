"""Context windows a provider declared in its live model catalog.

OpenCode Go's ``GET /models`` returns each row's ``limit.context`` (the input window). The
vendored price map lags behind Go's new models, so the catalog reader records the declared
number per ``<provider>:<model>`` in the config store. The token-pressure window asks here
first; pinned facts for Go's DeepSeek models remain a fallback before the first live fetch,
and any other model with no declared row falls through to the existing 200K fallback.

Only the size-based compaction check reads this. The legacy message-count path and the
skill-catalog budget keep their existing window lookup untouched.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Optional

log = logging.getLogger(__name__)


def _valid_tokens(value: object) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def record_declared_context_windows(
    provider_key: str, windows: Mapping[str, object], *, store=None
) -> None:
    """Persist ``{model_id: limit.context}`` from a live catalog under ``provider_key``.

    Invalid values are skipped and unchanged rows do not rewrite the config. Best-effort:
    a catalog fetch never fails over this capability note.
    """
    provider_key = (provider_key or "").strip()
    if not provider_key or not windows:
        return
    clean: dict[str, int] = {}
    for model_id, value in windows.items():
        mid = str(model_id or "").strip()
        tokens = _valid_tokens(value)
        if mid and tokens is not None:
            clean[f"{provider_key}:{mid}"] = tokens
    if not clean:
        return
    try:
        if store is None:
            from backend.db.model_config_store import ModelConfigStore

            store = ModelConfigStore()
        rows = dict(store.context_windows())
        changed = False
        for key, tokens in clean.items():
            prior = rows.get(key)
            if (
                isinstance(prior, dict)
                and _valid_tokens(prior.get("tokens")) == tokens
                and prior.get("source") == "declared"
            ):
                continue
            rows[key] = {"tokens": tokens, "source": "declared"}
            changed = True
        if changed:
            store.set_context_windows(rows)
    except Exception as exc:  # never fail a model-list read over a capability note
        log.debug(
            "record_declared_context_windows failed for %s: %s", provider_key, type(exc).__name__
        )


def declared_context_window(model: str, base_url: str = "", *, store=None) -> Optional[int]:
    """Input window for an OpenCode Go model: live-declared first, pinned fallback second.

    A non-Go endpoint returns None so its existing resolution is untouched. Never raises:
    an unreadable config falls back to the pinned facts rather than breaking a turn.
    """
    from backend.core.opencode_go import (
        OPENCODE_GO_PROVIDER_KEY,
        is_opencode_go_endpoint,
        opencode_go_context_window,
    )

    if not is_opencode_go_endpoint(base_url):
        return None
    model = (model or "").strip()
    if not model:
        return None
    try:
        if store is None:
            from backend.db.model_config_store import ModelConfigStore

            store = ModelConfigStore()
        row = store.context_windows().get(f"{OPENCODE_GO_PROVIDER_KEY}:{model}")
        if isinstance(row, dict):
            tokens = _valid_tokens(row.get("tokens"))
            if tokens is not None:
                return tokens
    except Exception as exc:
        log.debug("declared_context_window read failed for %s: %s", model, type(exc).__name__)
    return opencode_go_context_window(model)
