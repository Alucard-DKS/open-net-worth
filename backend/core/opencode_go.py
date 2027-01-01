"""OpenCode Go client facts shared by the provider catalog, API and OpenAI-compatible adapter.

OpenCode Go is a subscription gateway with two client requirements for inference requests
(https://opencode.ai/docs/console/go/#where-can-i-use-it):

  * a stable ``x-opencode-session`` id per conversation, so routing and prompt caching can
    follow that conversation; and
  * the client's own ``User-Agent`` rather than a generic SDK/library name.

The endpoint shape and the deterministic session-id mapping live here — a stdlib-only leaf
the db/api/ai layers may all import without crossing the dependency rule.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Optional
from urllib.parse import urlsplit

# The OpenAI-compatible surface of the Go plan. Old /zen/go URLs stay accepted aliases.
OPENCODE_GO_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
OPENCODE_GO_PROVIDER_KEY = "opencode_go"

# Fallback input windows for DeepSeek models while no live /models row has been learned yet
# (fresh install or a failed catalog fetch). Only DeepSeek gets a pinned fallback; minimax
# and other Go models rely on the persisted live value (or the existing 200K fallback).
# The gateway advertises these in data[].limit.context and the live value always wins.
OPENCODE_GO_CONTEXT_WINDOWS: dict[str, int] = {
    "deepseek-v4.1-flash": 1_000_000,
    "deepseek-v4-pro": 1_000_000,
    "deepseek-v4.1-flash-fast": 1_000_000,
}


def opencode_go_context_window(model: str) -> Optional[int]:
    """DeepSeek fallback window for a Go model; None for anything else (let callers fall through)."""
    return OPENCODE_GO_CONTEXT_WINDOWS.get((model or "").strip())


def is_opencode_go_endpoint(base_url: str) -> bool:
    """True for OpenCode Go's inference gateway (``/inference/go`` and the older
    ``/zen/go`` alias). Only that host+path earns the OpenCode-specific request headers.
    """
    parts = urlsplit((base_url or "").strip())
    host = (parts.hostname or "").lower()
    if host != "opencode.ai" and not host.endswith(".opencode.ai"):
        return False
    path = (parts.path or "").rstrip("/")
    return any(
        path == prefix or path.startswith(prefix + "/") for prefix in ("/inference/go", "/zen/go")
    )


def opencode_go_session_id(chat_session_id: Optional[str]) -> str:
    """OpenCode Go's stable per-conversation id for one request.

    A chat turn supplies its durable conversation id -> the same ``ses_`` value on every
    request of that conversation (all tool rounds, retries, providers built per turn).
    It is hashed so any conversation id stays a safe ASCII header value. A background call
    with no conversation gets a fresh id: it is its own one-off session, never a shared id
    across unrelated work.
    """
    raw = (chat_session_id or "").strip()
    if not raw:
        return f"ses_{uuid.uuid4().hex}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"ses_{digest[:32]}"


def opencode_go_user_agent() -> str:
    """OpenCode Go asks non-OpenCode clients to identify themselves, not as a generic SDK."""
    from backend.core.version import APP_VERSION

    return f"Open-Net-Worth/{APP_VERSION}"
