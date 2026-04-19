"""
main.py — Manager Agent FastAPI application

Endpoints:
  GET  /health              — health check
  POST /webhook/whatsapp    — receive WhatsApp message (Chatwoot format)
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse

from agent import handle_message
from scheduler import create_scheduler
from whatsapp import parse_incoming, send_whatsapp_reply

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    scheduler = create_scheduler()
    scheduler.start()
    log.info("Scheduler started — morning brief 09:00 HKT, evening summary 22:00 HKT")
    yield
    scheduler.shutdown(wait=False)
    log.info("Scheduler stopped.")


app = FastAPI(title="HR Manager Agent", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health():
    """Liveness probe for Zeabur."""
    return {"status": "ok", "service": "manager-agent"}


@app.post("/webhook/whatsapp")
async def webhook_whatsapp(request: Request):
    """
    Receive incoming WhatsApp message from Chatwoot webhook.
    Parse → run Manager Agent → reply via WhatsApp.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    log.info("Incoming webhook payload keys: %s", list(body.keys()))

    incoming = parse_incoming(body)
    if incoming is None:
        return JSONResponse({"status": "ignored"})

    log.info("Message from %s: %s", incoming["sender"], incoming["text"][:80])

    reply_text = await handle_message(
        user_message=incoming["text"],
        sender=incoming["sender"],
    )

    await send_whatsapp_reply(
        to=incoming["sender"],
        text=reply_text,
        conversation_id=incoming.get("conversation_id"),
    )

    return JSONResponse({"status": "ok"})


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    log.exception("Unhandled error on %s", request.url)
    return JSONResponse(status_code=500, content={"error": str(exc)})
