"""AI Route account limits via `GET /api/v1/me/usage`.

The account has one credit allowance per category (auto / uncensored /
premium / …), each with a 5-hour and a weekly window. The status bar has one
row for the agent, so it shows the tightest open category: that is the one
that stops the next request first.

Returns `{"five_hour": {"utilization": 0..1, "resets_at": epoch}, "seven_day": …}`.
"""
from datetime import datetime
from typing import Optional

from packages.adapters.ai_route import _get_json

WINDOWS = (("five_hour", "five_hour"), ("weekly", "seven_day"))


def fetch_rate_limits(key: str) -> Optional[dict]:
    if not key:
        return None
    return normalize_usage(_get_json("me/usage", key))


def normalize_usage(payload: dict) -> Optional[dict]:
    if not isinstance(payload, dict):
        return None
    limits = payload.get("limits")
    if not isinstance(limits, dict):
        return None
    out: dict = {}
    for category in limits.values():
        if not isinstance(category, dict) or category.get("locked"):
            continue
        if category.get("unlimited"):
            # Present and open but uncapped: 0% rather than nothing, unless a
            # capped category says more below.
            for _, dst in WINDOWS:
                out.setdefault(dst, {"utilization": 0.0})
            continue
        for src, dst in WINDOWS:
            window = category.get(src)
            if not isinstance(window, dict):
                continue
            percent = window.get("percent")
            if not isinstance(percent, (int, float)):
                continue
            entry: dict = {"utilization": max(0.0, min(1.0, float(percent) / 100.0))}
            resets = _parse_iso(window.get("resets_at"))
            if resets is not None:
                entry["resets_at"] = resets
            if dst not in out or entry["utilization"] >= out[dst]["utilization"]:
                out[dst] = entry
    return out or None


def _parse_iso(value) -> Optional[float]:
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None
