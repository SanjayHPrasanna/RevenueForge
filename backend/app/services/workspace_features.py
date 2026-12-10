"""Workspace features the super admin can switch off for everyone in the company (e.g. no Opportunities or Market insights).

A switched-off feature disappears from the menu and its API answers 403, for every person and for AI assistants (MCP),
because assistants call the same API. Deals, the knowledge library and Settings are the core and can't be switched off.
"""
from __future__ import annotations

import threading
import time

FEATURES: dict[str, dict] = {
    "opportunities": {"label": "Opportunities", "help": "RFPMart opportunities, fit scores and saved tenders (also their calendar dates and reminders)",
                      "api": ["/api/radar"], "pages": ["/app/opportunities"]},
    "market": {"label": "Market insights", "help": "Demand for your offerings counted from public tenders",
               "api": ["/api/insights/market"], "pages": ["/app/market"]},
    "calendar": {"label": "Calendar", "help": "Deadline calendar and the reminder badge", "api": ["/api/calendar"], "pages": ["/app/calendar"]},
    "winloss": {"label": "Win/loss", "help": "Win/loss analysis of closed deals", "api": ["/api/insights/winloss"], "pages": ["/app/winloss"]},
    "delivery": {"label": "Projects and Customer 360", "help": "Delivery projects after a win, and the customer view",
                 "api": ["/api/projects", "/api/clients"], "pages": ["/app/projects", "/app/clients"]},
    "graph": {"label": "Knowledge graph", "help": "The graph view of your library", "api": ["/api/graph"], "pages": ["/app/graph"]},
    "learning": {"label": "AI learning", "help": "What the AI has learned from your edits and outcomes", "api": ["/api/learning"], "pages": ["/app/learning"]},
    "maahi": {"label": "Maahi (in-app assistant)", "help": "The chat assistant inside the workspace", "api": ["/api/assistant/workspace"], "pages": []},
}

_cache: dict[str, tuple[float, list[str]]] = {}
_lock = threading.Lock()
TTL = 30


def disabled(settings: dict | None) -> list[str]:
    return [k for k in ((settings or {}).get("disabled_features") or []) if k in FEATURES]


def disabled_for(tid: str | None) -> list[str]:
    """Cached lookup for the request gate."""
    if not tid:
        return []
    now = time.time()
    with _lock:
        hit = _cache.get(tid)
        if hit and now - hit[0] < TTL:
            return hit[1]
    from ..db import SessionLocal
    from ..models import Tenant
    db = SessionLocal()
    try:
        t = db.get(Tenant, tid)
        off = disabled(t.settings if t else None)
    finally:
        db.close()
    with _lock:
        _cache[tid] = (now, off)
    return off


def invalidate(tid: str) -> None:
    with _lock:
        _cache.pop(tid, None)


def feature_for_path(path: str) -> str | None:
    for key, f in FEATURES.items():
        for p in f["api"]:
            if path == p or path.startswith(p + "/") or path.startswith(p + "?"):
                return key
    return None


def is_on(tid: str | None, key: str) -> bool:
    return key not in disabled_for(tid)
