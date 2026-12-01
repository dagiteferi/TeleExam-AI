import datetime

import pytest

from app.services.system_health import (
    evaluate_bot,
    format_bytes,
    format_duration,
    render_hours_projection,
    usage_status,
    worst,
)

UTC = datetime.timezone.utc


@pytest.mark.parametrize(
    "used,limit,expected",
    [(0, 500, "ok"), (374, 500, "ok"), (375, 500, "warning"), (449, 500, "warning"), (450, 500, "critical"),
     (900, 500, "critical"), (10, None, "ok"), (10, 0, "ok")],
)
def test_usage_status(used, limit, expected):
    assert usage_status(used, limit) == expected


def test_worst_prefers_problems_over_unknown():
    assert worst("ok", "unknown") == "unknown"
    assert worst("unknown", "warning", "ok") == "warning"
    assert worst("warning", "critical") == "critical"
    assert worst() == "ok"


def test_format_helpers():
    assert format_bytes(512) == "512 B"
    assert format_bytes(1536) == "1.5 KB"
    assert format_duration(59) == "0m"
    assert format_duration(3 * 3600 + 120) == "3h 2m"
    assert format_duration(2 * 86400 + 5 * 3600) == "2d 5h"


def test_render_one_service_fits_free_hours():
    # 30-day month: one always-on service needs 720 h, under the 750 h limit.
    now = datetime.datetime(2026, 11, 16, 0, 0, tzinfo=UTC)
    used, projected, runs_out = render_hours_projection(now, 1, 750)
    assert used == 15 * 24
    assert projected == 720
    assert runs_out is None


def test_render_two_services_run_out_mid_month():
    now = datetime.datetime(2026, 11, 2, 0, 0, tzinfo=UTC)
    used, projected, runs_out = render_hours_projection(now, 2, 750)
    assert used == 2 * 24
    assert projected == 1440
    # 750 h shared by two services lasts 375 h = 15 days 15 h.
    assert runs_out == datetime.datetime(2026, 11, 16, 15, 0, tzinfo=UTC)


def test_render_no_running_services():
    now = datetime.datetime(2026, 11, 10, tzinfo=UTC)
    assert render_hours_projection(now, 0, 750) == (0, 0, None)


def _bot(**webhook):
    base = {"ok": True, "url": "https://bot.example.com/webhook", "pending_update_count": 0,
            "last_error_message": None, "last_error_date": None}
    base.update(webhook)
    return {"ok": True, "expected_webhook_url": "https://bot.example.com/webhook", "webhook": base}


def test_bot_down_when_unreachable():
    assert evaluate_bot({"ok": False, "error": "timeout"}, 0)[0] == "critical"
    assert evaluate_bot(None, 0)[0] == "critical"


def test_bot_critical_when_webhook_points_elsewhere():
    status, summary, hint = evaluate_bot(_bot(url="https://other.hf.space/webhook"), 0)
    assert status == "critical"
    assert "other.hf.space" in summary
    assert evaluate_bot(_bot(url=""), 0)[0] == "critical"


def test_bot_warning_on_recent_telegram_error_only():
    now = 1_000_000
    recent = _bot(last_error_message="503 Service Unavailable", last_error_date=now - 60)
    old = _bot(last_error_message="503 Service Unavailable", last_error_date=now - 3600)
    assert evaluate_bot(recent, now)[0] == "warning"
    assert evaluate_bot(old, now)[0] == "ok"


def test_bot_warning_on_backlog_and_ok_otherwise():
    assert evaluate_bot(_bot(pending_update_count=50), 0)[0] == "warning"
    assert evaluate_bot(_bot(), 0) == ("ok", "Online and receiving messages.", None)
