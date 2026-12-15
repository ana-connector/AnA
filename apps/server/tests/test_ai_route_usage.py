from datetime import datetime, timezone

import pytest

from packages.observability.ai_route_usage import normalize_usage


def _window(percent, resets_at="2026-12-21T01:00:00.000Z"):
    return {"percent": percent, "resets_at": resets_at}


def test_tightest_open_category_wins_and_locked_is_ignored():
    payload = {
        "limits": {
            "auto": {"locked": True},
            "uncensored": {
                "locked": False, "unlimited": False,
                "weekly": _window(40), "five_hour": None,
            },
            "premium": {
                "locked": False, "unlimited": False,
                "weekly": _window(0.6), "five_hour": _window(5.6, "2026-12-15T06:20:44.174Z"),
            },
        }
    }

    windows = normalize_usage(payload)

    assert windows["five_hour"]["utilization"] == pytest.approx(0.056)
    assert windows["seven_day"]["utilization"] == pytest.approx(0.40)
    assert windows["five_hour"]["resets_at"] == pytest.approx(
        datetime(2026, 12, 15, 6, 20, 44, 174000, tzinfo=timezone.utc).timestamp()
    )


def test_sync_records_ai_route_windows(monkeypatch, tmp_path):
    from apps.server.app import usage_sync
    from packages.observability.limits import UsageTracker

    monkeypatch.setenv("ANA_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(
        usage_sync, "fetch_ai_route_limits",
        lambda key: {"five_hour": {"utilization": 0.25}} if key == "k" else None,
    )
    tracker = UsageTracker()

    assert usage_sync.sync_ai_route(tracker, "k")["refreshed"] is True
    five = next(w for w in tracker.snapshot()["tapie"]["windows"] if w["key"] == "five_hour")
    assert (five["utilization"], five["source"]) == (0.25, "reported")


def test_unlimited_only_reads_zero_and_all_locked_reads_nothing():
    assert normalize_usage({"limits": {"premium": {"locked": False, "unlimited": True}}}) == {
        "five_hour": {"utilization": 0.0},
        "seven_day": {"utilization": 0.0},
    }
    assert normalize_usage({"limits": {"auto": {"locked": True}}}) is None
    assert normalize_usage({"error": {"code": "invalid_token"}}) is None
