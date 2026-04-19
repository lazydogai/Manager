"""
memory.py — Supabase 讀寫：對話記憶 + candidate 搜尋

Tables used: conversations, candidates
"""

import logging
import os
from typing import Optional

from supabase import AsyncClient, acreate_client

log = logging.getLogger(__name__)

_client: Optional[AsyncClient] = None


async def _get_client() -> AsyncClient:
    """Lazy-init singleton Supabase async client."""
    global _client
    if _client is None:
        url = os.environ["SUPABASE_URL"]
        key = os.environ["SUPABASE_SERVICE_KEY"]
        _client = await acreate_client(url, key)
    return _client


# ── Conversation history ──────────────────────────────────────────────────────

async def save_message(
    role: str,
    content: str,
    candidate_id: Optional[str] = None,
) -> None:
    """Persist one conversation turn to Supabase."""
    client = await _get_client()
    row: dict = {"role": role, "content": content}
    if candidate_id:
        row["candidate_id"] = candidate_id

    result = await client.table("conversations").insert(row).execute()
    log.debug("Saved message id=%s role=%s", result.data[0].get("id"), role)


async def get_recent_history(limit: int = 20) -> list[dict]:
    """
    Fetch the last `limit` turns, oldest-first.
    Returns list of {"role": ..., "content": ...} for Claude messages format.
    """
    client = await _get_client()

    result = (
        await client.table("conversations")
        .select("role, content, created_at")
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )

    rows = result.data or []
    rows.reverse()
    return [{"role": r["role"], "content": r["content"]} for r in rows]


# ── Candidate search ──────────────────────────────────────────────────────────

async def search_candidate(query: str) -> list[dict]:
    """
    模糊搜尋 candidates table（name_en / name_zh / hkid）。
    返回最多 3 筆最相關記錄。

    Args:
        query: 搜尋關鍵字（名字、HKID 等）

    Returns:
        list of candidate dicts，最多 3 筆
    """
    if not query or len(query.strip()) < 1:
        return []

    client = await _get_client()
    q = query.strip()

    result = (
        await client.table("candidates")
        .select(
            "id, name_en, name_zh, hkid, phone, email, status, "
            "driving_licence, licence_expiry, google_drive_url"
        )
        .or_(f"name_en.ilike.%{q}%,name_zh.ilike.%{q}%,hkid.ilike.%{q}%")
        .eq("status", "active")
        .limit(3)
        .execute()
    )

    return result.data or []


def format_candidate_context(candidates: list[dict]) -> str:
    """
    將 candidate 列表格式化成 system prompt 用的文字。
    """
    if not candidates:
        return ""

    lines = ["【相關 Candidate 資料】"]
    for c in candidates:
        name = c.get("name_zh") or c.get("name_en") or "未知"
        hkid = c.get("hkid") or "—"
        phone = c.get("phone") or "—"
        email = c.get("email") or "—"
        licence = c.get("driving_licence") or "—"
        expiry = c.get("licence_expiry") or "—"
        drive = c.get("google_drive_url") or "—"

        lines.append(
            f"• {name}｜HKID: {hkid}｜電話: {phone}｜Email: {email}\n"
            f"  駕照: {licence}｜到期: {expiry}｜Drive: {drive}"
        )

    return "\n".join(lines)
