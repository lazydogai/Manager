"""
agent.py — Claude tool-calling loop (Manager Agent core)

handle_message() flow:
  1. Extract candidate keywords from message
  2. Search Supabase for matching candidates
  3. Load recent conversation history
  4. Build dynamic system prompt (date + candidate context + rules)
  5. Claude tool-calling loop (MAX_TOOL_ROUNDS)
  6. Save reply to Supabase, return text
"""

import json
import logging
import os
import re
from datetime import datetime, timezone, timedelta

import anthropic

from memory import (
    save_message,
    get_recent_history,
    search_candidate,
    format_candidate_context,
)
from tools import dispatch_tool

log = logging.getLogger(__name__)

MODEL = "claude-opus-4-7"
MAX_TOOL_ROUNDS = 5
HKT = timezone(timedelta(hours=8))

# ── Candidate keyword extraction ──────────────────────────────────────────────

_HKID_RE = re.compile(r"[A-Z]{1,2}\d{6}[A0-9]", re.IGNORECASE)
_ZH_NAME_RE = re.compile(r"[\u4e00-\u9fff]{2,4}")
_EN_NAME_RE = re.compile(r"\b[A-Z][a-z]{1,}\b")


def _extract_candidate_keywords(text: str) -> list[str]:
    """
    從訊息抽取可能係 candidate 識別符的關鍵字：
    HKID、中文名（2-4字）、英文姓名（大寫起頭）。
    """
    keywords: list[str] = []
    keywords.extend(_HKID_RE.findall(text))
    keywords.extend(_ZH_NAME_RE.findall(text))
    keywords.extend(_EN_NAME_RE.findall(text))
    # 去重，保留原序
    seen: set[str] = set()
    result: list[str] = []
    for k in keywords:
        if k not in seen:
            seen.add(k)
            result.append(k)
    return result


async def _resolve_candidates(text: str) -> list[dict]:
    """
    搜尋訊息中提到的 candidates，合併搜尋結果（去重）。
    返回最多 3 筆。
    """
    keywords = _extract_candidate_keywords(text)
    if not keywords:
        return []

    seen_ids: set[str] = set()
    candidates: list[dict] = []

    for kw in keywords[:5]:  # 最多搜尋 5 個關鍵字
        results = await search_candidate(kw)
        for c in results:
            cid = c.get("id", "")
            if cid not in seen_ids:
                seen_ids.add(cid)
                candidates.append(c)
                if len(candidates) >= 3:
                    break
        if len(candidates) >= 3:
            break

    return candidates


# ── Dynamic system prompt ─────────────────────────────────────────────────────

_WEEKDAY_ZH = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def _build_system_prompt(candidate_context: str) -> str:
    now = datetime.now(HKT)
    date_str = now.strftime(f"%Y年%m月%d日 {_WEEKDAY_ZH[now.weekday()]} %H:%M")

    parts = [
        f"而家係 {date_str}（香港時間）。",
        "",
        "你係 Priscilla 嘅 AI 助理（HR 公司），代表 LazyDog.AI 提供服務。",
        "",
        "工作守則：",
        "- 用廣東話口語回覆，自然友好，唔好係機械人語氣",
        "- 回覆要簡潔，唔好廢話",
        "- 如果唔確定係邊個 candidate，要問清楚",
        "- 工具失敗時，誠實告知 Priscilla，唔好假裝成功",
        "- 唔需要每次都用工具，打招呼或一般問題直接回覆即可",
    ]

    if candidate_context:
        parts += ["", candidate_context]

    parts += [
        "",
        "你可以使用的工具代表唔同 Sub-Agent，詳見工具列表。",
        "使用工具後，用工具結果嘅 summary 欄位組織你嘅回覆。",
    ]

    return "\n".join(parts)


# ── Tool schemas ──────────────────────────────────────────────────────────────

TOOLS: list[dict] = [
    {
        "name": "intake_get_candidate",
        "description": "查詢某個 candidate 嘅資料同文件狀態",
        "input_schema": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "候選人名字，可以係模糊名字"},
                "info_needed": {"type": "string", "description": "需要咩資料"},
            },
            "required": ["candidate_name"],
        },
    },
    {
        "name": "intake_process_document",
        "description": "處理新收到嘅文件，OCR 抽取資料",
        "input_schema": {
            "type": "object",
            "properties": {
                "drive_file_id": {"type": "string", "description": "Google Drive file ID"},
                "doc_type": {
                    "type": "string",
                    "enum": ["hkid", "driving_licence", "cv", "receipt", "other"],
                },
            },
            "required": ["drive_file_id", "doc_type"],
        },
    },
    {
        "name": "chase_daily_brief",
        "description": "獲取今日待辦事項同優先清單",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "chase_candidate_status",
        "description": "查詢某個 candidate 嘅所有進行中事項",
        "input_schema": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "候選人名字"},
            },
            "required": ["candidate_name"],
        },
    },
    {
        "name": "form_fill",
        "description": "幫某個 candidate 填寫指定表格",
        "input_schema": {
            "type": "object",
            "properties": {
                "candidate_name": {"type": "string", "description": "候選人名字"},
                "form_id": {"type": "string", "description": "表格 ID，例如 td63a、ir56b"},
            },
            "required": ["candidate_name", "form_id"],
        },
    },
    {
        "name": "form_confirm_and_export",
        "description": "確認 Word 版本後輸出最終 PDF",
        "input_schema": {
            "type": "object",
            "properties": {
                "form_job_id": {"type": "string", "description": "form_jobs table 嘅 UUID"},
            },
            "required": ["form_job_id"],
        },
    },
    {
        "name": "reply_draft",
        "description": "草擬回覆某個 email 或訊息",
        "input_schema": {
            "type": "object",
            "properties": {
                "message_content": {"type": "string", "description": "原始訊息內容"},
                "candidate_name": {"type": "string", "description": "相關候選人名字（如有）"},
            },
            "required": ["message_content"],
        },
    },
    {
        "name": "accounting_process",
        "description": "處理單據圖片，OCR 入數",
        "input_schema": {
            "type": "object",
            "properties": {
                "drive_file_id": {"type": "string", "description": "Google Drive file ID（單據圖片）"},
            },
            "required": ["drive_file_id"],
        },
    },
]


# ── Main entry point ──────────────────────────────────────────────────────────

async def handle_message(user_message: str, sender: str) -> str:
    """
    Run the full Manager Agent loop for one incoming WhatsApp message.

    Args:
        user_message: 用戶訊息文字
        sender: 用戶電話號碼（用作日誌）

    Returns:
        最終回覆文字，發送回 WhatsApp。
    """
    client = anthropic.AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    # Step 1: 存用戶訊息
    await save_message(role="user", content=user_message)

    # Step 2: 搵相關 candidates
    candidates = await _resolve_candidates(user_message)
    candidate_context = format_candidate_context(candidates)
    if candidates:
        log.info("Found %d candidate(s): %s", len(candidates), [c.get("name_en") or c.get("name_zh") for c in candidates])

    # Step 3: 載入最近 10 輪對話
    history = await get_recent_history(limit=10)

    # Step 4: Build messages（唔包含剛存的 user message，因為 history 已經有）
    # history 最後一條就係剛才存的 user message，直接用
    messages = history if history else [{"role": "user", "content": user_message}]

    # Step 5: tool-calling loop
    system_prompt = _build_system_prompt(candidate_context)

    for round_num in range(MAX_TOOL_ROUNDS):
        log.info("Claude call round %d/%d", round_num + 1, MAX_TOOL_ROUNDS)

        response = await client.messages.create(
            model=MODEL,
            max_tokens=2048,
            system=system_prompt,
            tools=TOOLS,
            messages=messages,
        )

        log.info("Stop reason: %s", response.stop_reason)

        if response.stop_reason == "end_turn":
            reply = _extract_text(response)
            await save_message(role="assistant", content=reply)
            return reply

        if response.stop_reason == "tool_use":
            messages.append({"role": "assistant", "content": response.content})

            tool_results = []
            for block in response.content:
                if block.type == "tool_use":
                    log.info("Tool: %s  Input: %s", block.name, json.dumps(block.input, ensure_ascii=False)[:200])
                    result = await dispatch_tool(block.name, block.input)
                    log.info("Tool result summary: %s", result.get("summary", "")[:100])
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(result, ensure_ascii=False),
                    })

            messages.append({"role": "user", "content": tool_results})
            continue

        log.warning("Unexpected stop_reason: %s", response.stop_reason)
        break

    fallback = "唔好意思，我而家有啲問題處理唔到你嘅請求，請稍後再試。"
    await save_message(role="assistant", content=fallback)
    return fallback


def _extract_text(response) -> str:
    """Extract plain text from Claude response (may contain mixed blocks)."""
    parts = [block.text for block in response.content if hasattr(block, "text")]
    return "\n".join(parts).strip() or "（無回覆內容）"
