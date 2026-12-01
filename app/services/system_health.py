"""
Checks behind the admin System Health page: is each service up, and how much of its
free-plan limit is used. Every check is best effort and never raises; a check that
cannot run reports status "unknown" with a hint on what it needs.
"""
from __future__ import annotations

import asyncio
import calendar
import datetime
import time
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.config import settings
from app.db.redis import get_redis_client
from app.models.announcement import Announcement, AnnouncementDelivery
from app.schemas.system_health import Detail, HealthStatus, ServiceHealth, UsageMeter

PROCESS_STARTED_AT = time.time()
MB = 1024 * 1024

# A pending announcement older than this means the bot is not sending (busy users can delay a few).
STUCK_ANNOUNCEMENT_MINUTES = 30
# Telegram errors newer than this make the bot card a warning.
RECENT_WEBHOOK_ERROR_MINUTES = 10

_ORDER = {"ok": 0, "unknown": 1, "warning": 2, "critical": 3}


# ── Pure helpers (unit tested) ───────────────────────────────────────────────

def usage_status(used: float, limit: float | None) -> HealthStatus:
    """ok below 75% of a limit, warning from 75%, critical from 90%."""
    if not limit:
        return "ok"
    share = used / limit
    if share >= 0.9:
        return "critical"
    if share >= 0.75:
        return "warning"
    return "ok"


def worst(*statuses: HealthStatus) -> HealthStatus:
    """The most serious status; "unknown" only wins over "ok"."""
    return max(statuses, key=lambda s: _ORDER[s], default="ok")


def format_bytes(value: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def format_duration(seconds: float) -> str:
    seconds = int(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def month_window(now: datetime.datetime) -> tuple[datetime.datetime, float, float]:
    """(start of this month in UTC, hours elapsed, hours in the month)."""
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    days = calendar.monthrange(now.year, now.month)[1]
    return start, (now - start).total_seconds() / 3600, days * 24.0


def render_hours_projection(
    now: datetime.datetime, active_free_services: int, free_hours: float
) -> tuple[float, float, datetime.datetime | None]:
    """
    Free instance hours are shared by every running free web service in a workspace.
    Assuming they all run all month: (hours used so far, hours by month end, when they run out).
    """
    start, elapsed, total = month_window(now)
    services = max(active_free_services, 0)
    used = services * elapsed
    projected = services * total
    runs_out = start + datetime.timedelta(hours=free_hours / services) if services and projected > free_hours else None
    return used, projected, runs_out


def evaluate_bot(health: dict[str, Any] | None, now_ts: float) -> tuple[HealthStatus, str, str | None]:
    """Status, summary and hint for the bot from its /internal/health answer."""
    if not health or not health.get("ok"):
        return "critical", "The bot is not responding.", (
            "Check the bot's host (e.g. Render) for a crash or suspension. Users get no replies "
            "and announcements wait in the queue until it is back."
        )
    webhook = health.get("webhook") or {}
    if not webhook.get("ok"):
        return "critical", "The bot is running but cannot reach Telegram.", None
    expected = health.get("expected_webhook_url")
    if expected and webhook.get("url") != expected:
        where = webhook.get("url") or "nowhere"
        return "critical", f"Telegram is sending messages to {where}, not to this bot.", (
            "Another copy of the bot (or a local run) took the webhook. Stop it; this bot "
            "takes the webhook back within a minute."
        )
    last_error_date = webhook.get("last_error_date")
    if last_error_date and now_ts - last_error_date < RECENT_WEBHOOK_ERROR_MINUTES * 60:
        return "warning", f"Telegram reported an error recently: {webhook.get('last_error_message')}", None
    if (webhook.get("pending_update_count") or 0) > 20:
        return "warning", f"{webhook['pending_update_count']} messages are waiting to be delivered to the bot.", None
    return "ok", "Online and receiving messages.", None


# ── Checks ───────────────────────────────────────────────────────────────────

def _bot_base_url() -> str | None:
    if not settings.bot_notify_url:
        return None
    return settings.bot_notify_url.split("/internal/", 1)[0]


def check_backend() -> ServiceHealth:
    return ServiceHealth(
        key="backend",
        name="Backend API",
        provider="Hugging Face",
        status="ok",
        summary="Online.",
        details=[
            Detail(label="Uptime", value=format_duration(time.time() - PROCESS_STARTED_AT)),
            Detail(label="Environment", value=settings.environment),
        ],
    )


async def check_database(conn: AsyncConnection) -> ServiceHealth:
    try:
        started = time.perf_counter()
        size = await conn.scalar(text("SELECT pg_database_size(current_database())"))
        latency = round((time.perf_counter() - started) * 1000)
    except Exception as e:
        return ServiceHealth(key="database", name="Database", provider="Supabase", status="critical",
                             summary="The database is not reachable.", hint=str(e)[:200])
    limit = settings.supabase_db_limit_mb
    used_mb = (size or 0) / MB
    return ServiceHealth(
        key="database",
        name="Database",
        provider="Supabase",
        status=usage_status(used_mb, limit),
        summary="Online.",
        latency_ms=latency,
        usage=[UsageMeter(label="Database size", used=round(used_mb, 1), limit=limit, unit="MB",
                          note="Supabase free plan")],
    )


async def check_storage(conn: AsyncConnection) -> ServiceHealth:
    try:
        row = (
            await conn.execute(
                text("SELECT count(*) AS files, coalesce(sum((metadata->>'size')::bigint), 0) AS bytes FROM storage.objects")
            )
        ).mappings().one()
    except Exception as e:
        await conn.rollback()
        return ServiceHealth(key="storage", name="File storage", provider="Supabase", status="unknown",
                             summary="Could not read storage usage.", hint=str(e)[:200])
    limit = settings.supabase_storage_limit_mb
    used_mb = row["bytes"] / MB
    return ServiceHealth(
        key="storage",
        name="File storage",
        provider="Supabase",
        status=usage_status(used_mb, limit),
        summary=f"{row['files']} files (payment receipts).",
        usage=[UsageMeter(label="Storage used", used=round(used_mb, 1), limit=limit, unit="MB",
                          note="Supabase free plan")],
    )


async def check_announcements(conn: AsyncConnection) -> ServiceHealth:
    pending = (AnnouncementDelivery.status == "pending") & Announcement.deleted_at.is_(None)
    try:
        row = (
            await conn.execute(
                select(func.count(AnnouncementDelivery.id), func.min(AnnouncementDelivery.created_at))
                .join(Announcement, AnnouncementDelivery.announcement_id == Announcement.id)
                .where(pending, Announcement.bot_id.is_not_distinct_from(settings.telegram_bot_id))
            )
        ).one()
    except Exception as e:
        await conn.rollback()
        return ServiceHealth(key="announcements", name="Announcement queue", provider="TeleExam",
                             status="unknown", summary="Could not read the queue.", hint=str(e)[:200])
    count, oldest = row
    if not count:
        return ServiceHealth(key="announcements", name="Announcement queue", provider="TeleExam",
                             status="ok", summary="Nothing waiting to be sent.")
    age_min = (datetime.datetime.now(datetime.timezone.utc) - oldest).total_seconds() / 60
    stuck = age_min > STUCK_ANNOUNCEMENT_MINUTES
    return ServiceHealth(
        key="announcements",
        name="Announcement queue",
        provider="TeleExam",
        status="warning" if stuck else "ok",
        summary=f"{count} messages waiting to be sent.",
        details=[Detail(label="Oldest waiting", value=format_duration(age_min * 60))],
        hint=(
            "Messages have been waiting a long time. A few can wait for users busy in an exam, "
            "but many usually means the bot is down."
        ) if stuck else None,
    )


async def check_backend_redis() -> ServiceHealth:
    try:
        redis = await get_redis_client()
        started = time.perf_counter()
        await asyncio.wait_for(redis.ping(), timeout=5)
        latency = round((time.perf_counter() - started) * 1000)
        keys = await asyncio.wait_for(redis.dbsize(), timeout=5)
        stats = await asyncio.wait_for(redis.info("stats"), timeout=5)
    except Exception as e:
        return ServiceHealth(key="backend_redis", name="Backend Redis", provider="Redis", status="critical",
                             summary="Not reachable. Exams and AI chats depend on it.", hint=str(e)[:200])
    return ServiceHealth(
        key="backend_redis",
        name="Backend Redis",
        provider="Redis",
        status="ok",
        summary="Online (exam sessions, rate limits).",
        latency_ms=latency,
        details=[
            Detail(label="Keys", value=str(keys)),
            Detail(label="Commands since restart", value=f"{stats.get('total_commands_processed', 0):,}"),
            Detail(label="Host", value=settings.REDIS_HOST),
        ],
    )


async def fetch_bot_health(client: httpx.AsyncClient) -> dict[str, Any] | None:
    base = _bot_base_url()
    if not base:
        return None
    try:
        resp = await client.get(
            f"{base}/internal/health",
            headers={"X-Telegram-Secret": settings.telegram_webhook_secret},
            timeout=60.0,  # a sleeping free host can take ~50s to wake
        )
    except httpx.TimeoutException:
        return {"ok": False, "error": "No answer within 60 seconds (the host is down or still waking up)."}
    except httpx.ConnectError:
        return {"ok": False, "error": "Could not connect to the bot's host."}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    if resp.status_code == 404:
        return {"ok": False, "error": "missing_endpoint"}
    if resp.status_code == 401:
        return {"ok": False, "error": "unauthorized"}
    try:
        return resp.json()
    except ValueError:
        return {"ok": False, "error": f"HTTP {resp.status_code}"}


def bot_services(health: dict[str, Any] | None) -> list[ServiceHealth]:
    """The bot card and its Redis card from the bot's own health answer."""
    host = urlparse(_bot_base_url() or "").hostname or "not configured"
    if health is None:
        return [ServiceHealth(key="bot", name="Telegram bot", provider="Telegram", status="unknown",
                              summary="BOT_NOTIFY_URL is not set on the backend, so the bot can't be checked.")]
    if health.get("error") == "missing_endpoint":
        return [ServiceHealth(key="bot", name="Telegram bot", provider="Telegram", status="unknown",
                              summary="The bot is online but too old to report its health.",
                              hint="Deploy the latest bot code to enable this check.",
                              details=[Detail(label="Host", value=host)])]

    if health.get("error") == "unauthorized":
        return [ServiceHealth(key="bot", name="Telegram bot", provider="Telegram", status="critical",
                              summary="The bot is online but rejected the backend's secret.",
                              hint=("BACKEND_SECRET on the bot must equal TELEGRAM_WEBHOOK_SECRET on the backend. "
                                    "Until they match, admin notifications and announcements fail."),
                              details=[Detail(label="Host", value=host)])]

    status, summary, hint = evaluate_bot(health, time.time())
    details = [Detail(label="Host", value=host)]
    if health.get("ok"):
        webhook = health.get("webhook") or {}
        details += [
            Detail(label="Uptime", value=format_duration(health.get("uptime_seconds") or 0)),
            Detail(label="Waiting messages", value=str(webhook.get("pending_update_count", "?"))),
        ]
        if webhook.get("last_error_message"):
            when = datetime.datetime.fromtimestamp(webhook["last_error_date"], datetime.timezone.utc)
            details.append(Detail(label="Last Telegram error",
                                  value=f"{webhook['last_error_message']} ({when:%b %d %H:%M} UTC)"))
    elif health.get("error"):
        details.append(Detail(label="Error", value=str(health["error"])))
    services = [ServiceHealth(key="bot", name="Telegram bot", provider="Telegram", status=status,
                              summary=summary, hint=hint, details=details)]

    redis = health.get("redis") if health.get("ok") else None
    if redis is not None:
        if redis.get("ok"):
            services.append(ServiceHealth(
                key="bot_redis", name="Bot Redis", provider="Redis", status="ok",
                summary="Online (students' bot sessions).", latency_ms=redis.get("latency_ms"),
                details=[
                    Detail(label="Keys", value=str(redis.get("keys"))),
                    Detail(label="Commands since restart", value=f"{redis.get('total_commands_processed') or 0:,}"),
                ],
            ))
        else:
            services.append(ServiceHealth(
                key="bot_redis", name="Bot Redis", provider="Redis", status="critical",
                summary="The bot can't reach its Redis. Students' sessions don't work.",
                hint=redis.get("error"),
            ))
    return services


async def check_render(client: httpx.AsyncClient, now: datetime.datetime) -> ServiceHealth:
    free_hours = settings.render_free_hours
    _, _, month_hours = month_window(now)
    base = ServiceHealth(key="render", name="Bot hosting", provider="Render", status="unknown", summary="")
    if not settings.render_api_key:
        used, projected, _ = render_hours_projection(now, 1, free_hours)
        base.summary = "Estimate for the bot alone (Render API key not set)."
        base.status = usage_status(used, free_hours)
        base.usage = [UsageMeter(label="Free instance hours (estimate)", used=round(used), limit=free_hours,
                                 unit="h", note=f"About {projected:.0f} h by month end")]
        base.hint = ("Set RENDER_API_KEY on the backend to count every running free service in the "
                     "workspace and see whether the bot is suspended.")
        return base

    try:
        resp = await client.get(
            "https://api.render.com/v1/services",
            params={"limit": 100},
            headers={"Authorization": f"Bearer {settings.render_api_key}", "Accept": "application/json"},
            timeout=15.0,
        )
        resp.raise_for_status()
        services = [item.get("service", item) for item in resp.json()]
    except Exception as e:
        base.summary = "Could not reach the Render API."
        base.hint = str(e)[:200]
        return base

    bot_host = urlparse(_bot_base_url() or "").hostname
    bot = next((s for s in services if bot_host and bot_host in ((s.get("serviceDetails") or {}).get("url") or "")), None)
    owner = bot.get("ownerId") if bot else None

    def is_running_free_web(s: dict) -> bool:
        details = s.get("serviceDetails") or {}
        return (
            s.get("type") == "web_service"
            and details.get("plan") == "free"
            and s.get("suspended") != "suspended"
            and (owner is None or s.get("ownerId") == owner)
        )

    running = [s for s in services if is_running_free_web(s)]
    used, projected, runs_out = render_hours_projection(now, len(running), free_hours)
    status = worst(usage_status(used, free_hours), "warning" if runs_out else "ok")
    summary = f"{len(running)} free service(s) running in the bot's workspace."
    hint = None
    if bot and bot.get("suspended") == "suspended":
        status, summary = "critical", "The bot's Render service is suspended."
        hint = "Resume it in Render. If the free hours ran out, suspend other free services or upgrade the bot."
    elif runs_out:
        hint = (f"At this rate the free hours run out around {runs_out:%b %d}. Suspend free services you "
                "don't need, or move the bot to a paid plan.")
    return ServiceHealth(
        key="render",
        name="Bot hosting",
        provider="Render",
        status=status,
        summary=summary,
        usage=[UsageMeter(label="Free instance hours (estimate)", used=round(used), limit=free_hours, unit="h",
                          note=f"About {projected:.0f} h by month end ({month_hours:.0f} h in the month per service)")],
        details=[Detail(label="Running free services", value=", ".join(s.get("name", "?") for s in running) or "none")],
        hint=hint,
    )


def _monthly_requests(stats: dict[str, Any]) -> float | None:
    for key in ("total_monthly_requests", "monthly_request_count"):
        if isinstance(stats.get(key), (int, float)):
            return float(stats[key])
    daily = stats.get("dailyrequests")
    if isinstance(daily, list):
        try:
            return float(sum(point.get("y", 0) for point in daily))
        except Exception:
            return None
    return None


async def check_upstash(client: httpx.AsyncClient) -> list[ServiceHealth]:
    if not (settings.upstash_email and settings.upstash_api_key):
        return [ServiceHealth(
            key="upstash", name="Redis monthly usage", provider="Upstash", status="unknown",
            summary="Not connected.",
            hint=("Set UPSTASH_EMAIL and UPSTASH_API_KEY on the backend (Upstash console → Account → "
                  "Management API) to see monthly command usage against the free limit."),
        )]
    auth = (settings.upstash_email, settings.upstash_api_key)
    try:
        resp = await client.get("https://api.upstash.com/v2/redis/databases", auth=auth, timeout=15.0)
        resp.raise_for_status()
        databases = resp.json()
    except Exception as e:
        return [ServiceHealth(key="upstash", name="Redis monthly usage", provider="Upstash", status="unknown",
                              summary="Could not reach the Upstash API.", hint=str(e)[:200])]

    limit = settings.upstash_free_monthly_commands

    async def one(db: dict) -> ServiceHealth:
        name = db.get("database_name") or db.get("endpoint") or "database"
        try:
            stats_resp = await client.get(
                f"https://api.upstash.com/v2/redis/stats/{db['database_id']}", auth=auth, timeout=15.0
            )
            stats_resp.raise_for_status()
            used = _monthly_requests(stats_resp.json())
        except Exception as e:
            return ServiceHealth(key=f"upstash:{name}", name=f"Upstash: {name}", provider="Upstash",
                                 status="unknown", summary="Could not read usage.", hint=str(e)[:200])
        if used is None:
            return ServiceHealth(key=f"upstash:{name}", name=f"Upstash: {name}", provider="Upstash",
                                 status="unknown", summary="Usage not reported by Upstash.")
        return ServiceHealth(
            key=f"upstash:{name}",
            name=f"Upstash: {name}",
            provider="Upstash",
            status=usage_status(used, limit),
            summary="Commands this month against the free plan.",
            usage=[UsageMeter(label="Commands this month", used=used, limit=limit, unit="",
                              note="Resets monthly. Pay-as-you-go costs about $0.20 per 100k beyond it.")],
            details=[Detail(label="Endpoint", value=str(db.get("endpoint", "")))],
        )

    return list(await asyncio.gather(*(one(db) for db in databases)))


async def check_ai(client: httpx.AsyncClient) -> ServiceHealth:
    try:
        started = time.perf_counter()
        resp = await client.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {settings.groq_api_key}"},
            timeout=10.0,
        )
        latency = round((time.perf_counter() - started) * 1000)
    except Exception as e:
        return ServiceHealth(key="ai", name="AI tutor", provider="Groq", status="critical",
                             summary="Groq is not reachable. AI features fail.", hint=str(e)[:200])
    if resp.status_code in (401, 403):
        return ServiceHealth(key="ai", name="AI tutor", provider="Groq", status="critical",
                             summary="The Groq API key was rejected.", hint="Check GROQ_API_KEY on the backend.")
    if resp.status_code == 429:
        return ServiceHealth(key="ai", name="AI tutor", provider="Groq", status="warning",
                             summary="Groq is rate-limiting requests right now.")
    if resp.status_code != 200:
        return ServiceHealth(key="ai", name="AI tutor", provider="Groq", status="warning",
                             summary=f"Groq answered HTTP {resp.status_code}.")
    return ServiceHealth(key="ai", name="AI tutor", provider="Groq", status="ok", summary="Online.",
                         latency_ms=latency, details=[Detail(label="Model", value=settings.groq_model)])


async def collect(conn: AsyncConnection) -> list[ServiceHealth]:
    now = datetime.datetime.now(datetime.timezone.utc)
    # One DB connection: run its queries one after another.
    database = await check_database(conn)
    storage = await check_storage(conn)
    announcements = await check_announcements(conn)

    async with httpx.AsyncClient() as client:
        bot_health, render, upstash, ai, backend_redis = await asyncio.gather(
            fetch_bot_health(client),
            check_render(client, now),
            check_upstash(client),
            check_ai(client),
            check_backend_redis(),
        )

    return [
        *bot_services(bot_health),
        render,
        check_backend(),
        database,
        storage,
        backend_redis,
        *upstash,
        ai,
        announcements,
    ]
