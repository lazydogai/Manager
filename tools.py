"""
tools.py — Dispatch Manager tool calls to n8n Sub-Agent webhooks

Each tool function:
  - Reads its webhook URL from ENV
  - POSTs the payload
  - Returns a dict matching the Standard Response Format
"""

import logging
import os
from typing import Any

import httpx

log = logging.getLogger(__name__)

TIMEOUT = 30  # seconds per sub-agent call

# ── ENV webhook URLs ─────────────────────────────────────────────────────────

def _url(env_key: str) -> str:
    """Resolve a webhook URL from ENV, raise clearly if missing."""
    val = os.environ.get(env_key)
    if not val:
        raise RuntimeError(f"ENV var {env_key!r} is not set.")
    return val


# ── Standard Response Format helper ─────────────────────────────────────────

def _error_response(agent: str, message: str) -> dict:
    return {
        "status": "error",
        "agent": agent,
        "result": {},
        "summary": message,
        "next_action": None,
    }


async def _post(url: str, payload: dict) -> dict:
    """POST to a sub-agent webhook and return parsed JSON response."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        return resp.json()


# ── Tool implementations ──────────────────────────────────────────────────────

async def intake_get_candidate(candidate_name: str, info_needed: str = "") -> dict:
    """Query a candidate's data and document status via Intake Agent."""
    url = _url("N8N_INTAKE_WEBHOOK_URL")
    payload = {
        "action": "get_candidate",
        "candidate_name": candidate_name,
        "info_needed": info_needed,
    }
    return await _post(url, payload)


async def intake_process_document(drive_file_id: str, doc_type: str) -> dict:
    """Trigger OCR processing on a document via Intake Agent."""
    url = _url("N8N_INTAKE_WEBHOOK_URL")
    payload = {
        "action": "process_document",
        "drive_file_id": drive_file_id,
        "doc_type": doc_type,
    }
    return await _post(url, payload)


async def chase_daily_brief() -> dict:
    """Get today's priority task list from Chase Agent."""
    url = _url("N8N_CHASE_WEBHOOK_URL")
    return await _post(url, {"action": "daily_brief"})


async def chase_candidate_status(candidate_name: str) -> dict:
    """Get all in-progress items for a candidate from Chase Agent."""
    url = _url("N8N_CHASE_WEBHOOK_URL")
    return await _post(url, {"action": "candidate_status", "candidate_name": candidate_name})


async def form_fill(candidate_name: str, form_id: str) -> dict:
    """Trigger form filling for a candidate via Form Agent."""
    url = _url("N8N_FORM_WEBHOOK_URL")
    return await _post(url, {"action": "fill", "candidate_name": candidate_name, "form_id": form_id})


async def form_confirm_and_export(form_job_id: str) -> dict:
    """Confirm Word and export final PDF via Form Agent."""
    url = _url("N8N_FORM_WEBHOOK_URL")
    return await _post(url, {"action": "confirm_export", "form_job_id": form_job_id})


async def reply_draft(message_content: str, candidate_name: str = "") -> dict:
    """Draft a reply to a message via Reply Agent."""
    url = _url("N8N_REPLY_WEBHOOK_URL")
    return await _post(
        url,
        {
            "action": "draft",
            "message_content": message_content,
            "candidate_name": candidate_name,
        },
    )


async def accounting_process(drive_file_id: str) -> dict:
    """Process a receipt image via Accounting Agent."""
    url = _url("N8N_ACCOUNTING_WEBHOOK_URL")
    return await _post(url, {"action": "process", "drive_file_id": drive_file_id})


# ── Router ────────────────────────────────────────────────────────────────────

_TOOL_MAP: dict[str, Any] = {
    "intake_get_candidate": intake_get_candidate,
    "intake_process_document": intake_process_document,
    "chase_daily_brief": chase_daily_brief,
    "chase_candidate_status": chase_candidate_status,
    "form_fill": form_fill,
    "form_confirm_and_export": form_confirm_and_export,
    "reply_draft": reply_draft,
    "accounting_process": accounting_process,
}


async def dispatch_tool(name: str, inputs: dict) -> dict:
    """
    Route a Claude tool_use call to the appropriate sub-agent function.
    Returns a Standard Response Format dict.
    """
    fn = _TOOL_MAP.get(name)
    if fn is None:
        log.error("Unknown tool: %s", name)
        return _error_response("manager", f"唔識呢個工具：{name}")

    try:
        return await fn(**inputs)
    except httpx.HTTPStatusError as e:
        log.exception("HTTP error calling tool %s", name)
        return _error_response(name, f"Sub-agent 返回錯誤 {e.response.status_code}")
    except Exception as e:
        log.exception("Error dispatching tool %s", name)
        return _error_response(name, f"工具執行失敗：{e}")
