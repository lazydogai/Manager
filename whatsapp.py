"""
whatsapp.py — WhatsApp 收發訊息

支援兩種 incoming webhook 格式：
  - Chatwoot  (WHATSAPP_PROVIDER=chatwoot)
  - Twilio    (WHATSAPP_PROVIDER=twilio)

發送方向同樣按 WHATSAPP_PROVIDER 選擇。
"""

import logging
import os
from typing import Optional

import httpx

log = logging.getLogger(__name__)

PROVIDER = os.environ.get("WHATSAPP_PROVIDER", "chatwoot").lower()


# ── Incoming parsing ──────────────────────────────────────────────────────────

def parse_incoming(body: dict) -> Optional[dict]:
    """
    Parse platform webhook payload into a unified dict:
      { "sender": str, "text": str, "conversation_id": str | None }

    Returns None if the payload is not an inbound user message.
    """
    if PROVIDER == "chatwoot":
        return _parse_chatwoot(body)
    if PROVIDER == "twilio":
        return _parse_twilio(body)
    log.warning("Unknown WHATSAPP_PROVIDER=%s, trying chatwoot format", PROVIDER)
    return _parse_chatwoot(body)


def _parse_chatwoot(body: dict) -> Optional[dict]:
    """
    Chatwoot webhook format (event: message_created, message_type: incoming).
    https://www.chatwoot.com/docs/product/channels/whatsapp/
    """
    if body.get("event") != "message_created":
        return None
    msg = body.get("message_payload", body)
    if msg.get("message_type") != "incoming":
        return None

    sender_phone = (
        body.get("contact", {}).get("phone_number")
        or body.get("meta", {}).get("sender", {}).get("phone_number")
        or "unknown"
    )
    text = msg.get("content", "").strip()
    if not text:
        return None

    return {
        "sender": sender_phone,
        "text": text,
        "conversation_id": str(body.get("conversation", {}).get("id", "")),
    }


def _parse_twilio(body: dict) -> Optional[dict]:
    """
    Twilio WhatsApp webhook — form-encoded body (already parsed by FastAPI as JSON dict
    when the middleware decodes it, or raw form data).
    Key fields: From, Body.
    """
    sender = body.get("From", "").replace("whatsapp:", "").strip()
    text = body.get("Body", "").strip()
    if not sender or not text:
        return None
    return {
        "sender": sender,
        "text": text,
        "conversation_id": body.get("SmsMessageSid"),
    }


# ── Outgoing sending ──────────────────────────────────────────────────────────

async def send_whatsapp_reply(
    to: str,
    text: str,
    conversation_id: Optional[str] = None,
) -> None:
    """
    Send a WhatsApp message back to the user.
    Routes to Chatwoot or Twilio based on WHATSAPP_PROVIDER.
    """
    if PROVIDER == "chatwoot":
        await _send_chatwoot(conversation_id=conversation_id, text=text)
    elif PROVIDER == "twilio":
        await _send_twilio(to=to, text=text)
    else:
        log.error("Unknown WHATSAPP_PROVIDER=%s, cannot send reply", PROVIDER)


async def _send_chatwoot(conversation_id: Optional[str], text: str) -> None:
    """Reply inside an existing Chatwoot conversation."""
    if not conversation_id:
        log.error("Chatwoot: conversation_id required to send reply, got None")
        return

    base_url = os.environ["CHATWOOT_BASE_URL"].rstrip("/")
    api_key = os.environ["CHATWOOT_API_KEY"]
    account_id = os.environ["CHATWOOT_ACCOUNT_ID"]

    url = f"{base_url}/api/v1/accounts/{account_id}/conversations/{conversation_id}/messages"
    headers = {"api_access_token": api_key, "Content-Type": "application/json"}
    payload = {"content": text, "message_type": "outgoing", "private": False}

    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code not in (200, 201):
            log.error("Chatwoot send failed %d: %s", resp.status_code, resp.text[:300])
        else:
            log.info("Chatwoot reply sent to conversation %s", conversation_id)


async def _send_twilio(to: str, text: str) -> None:
    """Send via Twilio WhatsApp API."""
    account_sid = os.environ["TWILIO_ACCOUNT_SID"]
    auth_token = os.environ["TWILIO_AUTH_TOKEN"]
    from_number = os.environ["TWILIO_WHATSAPP_FROM"]  # e.g. whatsapp:+14155238886

    to_wa = f"whatsapp:{to}" if not to.startswith("whatsapp:") else to

    url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
    payload = {"From": from_number, "To": to_wa, "Body": text}

    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(url, data=payload, auth=(account_sid, auth_token))
        if resp.status_code not in (200, 201):
            log.error("Twilio send failed %d: %s", resp.status_code, resp.text[:300])
        else:
            log.info("Twilio reply sent to %s", to)
