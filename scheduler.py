"""
scheduler.py — 定時任務（APScheduler）

兩個定時任務，喺 FastAPI lifespan 入面啟動：
  - 09:00 HKT：早報（今日待辦）
  - 22:00 HKT：晚報（今日完成統計）

需要 ENV：
  PRISCILLA_PHONE  — Priscilla 嘅 WhatsApp 號碼（e.g. +85291234567）
"""

import logging
import os
from datetime import datetime, timezone, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from tools import dispatch_tool
from whatsapp import send_whatsapp_reply

log = logging.getLogger(__name__)

HKT = timezone(timedelta(hours=8))


def _priscilla_phone() -> str:
    phone = os.environ.get("PRISCILLA_PHONE", "")
    if not phone:
        log.error("PRISCILLA_PHONE not set — scheduled messages will be skipped")
    return phone


# ── Job functions ─────────────────────────────────────────────────────────────

async def job_morning_brief() -> None:
    """09:00 HKT — 拉今日待辦，推送早報俾 Priscilla。"""
    phone = _priscilla_phone()
    if not phone:
        return

    log.info("Running morning brief job")
    try:
        result = await dispatch_tool("chase_daily_brief", {})
        summary = result.get("summary", "")
        items = result.get("result", {}).get("items", [])

        today = datetime.now(HKT).strftime("%Y年%m月%d日 %A")

        if items:
            lines = [f"• {item}" for item in items]
            body = "\n".join(lines)
            text = f"早晨！今日係 {today}。\n\n📋 今日待辦：\n{body}"
        else:
            text = f"早晨！今日係 {today}。\n\n✅ 暫時冇特別待辦事項，繼續加油！"

        await send_whatsapp_reply(to=phone, text=text)
        log.info("Morning brief sent to %s", phone)

    except Exception:
        log.exception("Morning brief job failed")


async def job_evening_summary() -> None:
    """22:00 HKT — 統計今日完成任務，推送晚報俾 Priscilla。"""
    phone = _priscilla_phone()
    if not phone:
        return

    log.info("Running evening summary job")
    try:
        from memory import _get_client

        client = await _get_client()
        today_start = datetime.now(HKT).replace(hour=0, minute=0, second=0, microsecond=0)
        today_start_utc = today_start.astimezone(timezone.utc).isoformat()

        # 今日完成嘅任務
        done_result = (
            await client.table("tasks")
            .select("task_type, description, candidate_id")
            .eq("status", "done")
            .gte("completed_at", today_start_utc)
            .execute()
        )
        done_tasks = done_result.data or []

        # 今日仍 pending 嘅任務
        pending_result = (
            await client.table("tasks")
            .select("task_type, description, priority")
            .in_("status", ["pending", "in_progress", "waiting_confirm"])
            .execute()
        )
        pending_tasks = pending_result.data or []

        today_str = datetime.now(HKT).strftime("%m月%d日")

        if done_tasks:
            done_lines = [f"✅ {t.get('description', t.get('task_type', ''))}" for t in done_tasks]
            done_body = "\n".join(done_lines)
        else:
            done_body = "今日未有完成任務記錄"

        if pending_tasks:
            urgent = [t for t in pending_tasks if t.get("priority") == 1]
            pending_body = f"（仍有 {len(pending_tasks)} 項待處理"
            if urgent:
                pending_body += f"，其中 {len(urgent)} 項緊急"
            pending_body += "）"
        else:
            pending_body = ""

        text = (
            f"今日（{today_str}）工作總結：\n\n"
            f"{done_body}\n\n"
            f"{pending_body}\n\n"
            f"今日辛苦了，明天見！🌙"
        ).strip()

        await send_whatsapp_reply(to=phone, text=text)
        log.info("Evening summary sent to %s", phone)

    except Exception:
        log.exception("Evening summary job failed")


# ── Scheduler setup ───────────────────────────────────────────────────────────

def create_scheduler() -> AsyncIOScheduler:
    """
    Build and return the APScheduler instance (not yet started).
    Call scheduler.start() inside FastAPI lifespan.
    """
    scheduler = AsyncIOScheduler(timezone=HKT)

    scheduler.add_job(
        job_morning_brief,
        trigger=CronTrigger(hour=9, minute=0, timezone=HKT),
        id="morning_brief",
        name="Morning Brief",
        replace_existing=True,
        misfire_grace_time=300,
    )

    scheduler.add_job(
        job_evening_summary,
        trigger=CronTrigger(hour=22, minute=0, timezone=HKT),
        id="evening_summary",
        name="Evening Summary",
        replace_existing=True,
        misfire_grace_time=300,
    )

    return scheduler
