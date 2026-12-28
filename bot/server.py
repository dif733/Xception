"""Сервер: веб-чат для жюри и webhook WhatsApp Cloud API. Логика у обоих одна, в dialog.py.

Запуск: uvicorn bot.server:app --port 8000
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from .dialog import Bot
from .nlu import Gemini
from .store import Store
from .texts import T

load_dotenv()
logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("server")

@asynccontextmanager
async def warm_up(_):
    """Первый запрос к Gemini самый долгий, поэтому делаем его при запуске, а не при первом госте."""
    if bot.gemini.client is not None:
        task = asyncio.create_task(bot.gemini.call(bot.gemini.models[0], "Сообщение гостя: плов"))
        yield
        task.cancel()
    else:
        yield


app = FastAPI(lifespan=warm_up, docs_url=None, redoc_url=None, openapi_url=None)
bot = Bot(Gemini(), Store())
seen: OrderedDict[str, None] = OrderedDict()       # Meta может прислать одно сообщение несколько раз


class ChatIn(BaseModel):
    session: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")
    text: str = Field(min_length=1, max_length=1000)


@app.get("/")
def page():
    return FileResponse(Path(__file__).parent / "chat.html")


@app.get("/health")
def health():
    return {"ok": True, "gemini": bot.gemini.client is not None, "models": bot.gemini.status, "whatsapp": bool(os.getenv("WHATSAPP_TOKEN"))}


@app.post("/api/chat")
async def chat(message: ChatIn):
    return {"reply": await bot.handle("web:" + message.session, message.text)}


# --- панель оператора: логин любой, пароль из .env ---
def operator(given: HTTPBasicCredentials = Depends(HTTPBasic())):
    password = os.getenv("OPERATOR_PASSWORD", "")
    if not password or not secrets.compare_digest(given.password.encode(), password.encode()):
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


class StatusIn(BaseModel):
    status: str


@app.get("/operator", dependencies=[Depends(operator)])
def operator_page():
    return FileResponse(Path(__file__).parent / "operator.html")


@app.get("/api/operator", dependencies=[Depends(operator)])
async def operator_data():
    return bot.store.panel()


@app.post("/api/operator/orders/{order_id}", dependencies=[Depends(operator)])
async def operator_status(order_id: int, change: StatusIn):
    if not bot.store.set_status(order_id, change.status):
        raise HTTPException(400)
    return {"ok": True}


@app.get("/webhook")
def verify(request: Request):
    q, expected = request.query_params, os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    given = q.get("hub.verify_token", "")
    if expected and q.get("hub.mode") == "subscribe" and hmac.compare_digest(given.encode(), expected.encode()):
        return PlainTextResponse(q.get("hub.challenge", ""))
    return Response(status_code=403)


def signature_ok(body: bytes, header: str) -> bool:
    secret = os.getenv("WHATSAPP_APP_SECRET", "")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(secret) and hmac.compare_digest(header.encode(), expected.encode())


@app.post("/webhook")
async def receive(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not signature_ok(body, request.headers.get("X-Hub-Signature-256", "")):
        return Response(status_code=403)
    for entry in json.loads(body).get("entry", []):
        for change in entry.get("changes", []):
            for message in change.get("value", {}).get("messages", []):
                if message.get("id") in seen:
                    continue
                seen[message.get("id")] = None
                while len(seen) > 10_000:
                    seen.popitem(last=False)
                background.add_task(answer, message)
    return Response(status_code=200)               # отвечаем сразу, иначе Meta пришлёт сообщение повторно


async def answer(message: dict) -> None:
    phone, user_id = message.get("from"), message.get("from_user_id")
    key = "wa:" + str(phone or user_id)
    if message.get("type") == "text":
        reply = await bot.handle(key, message["text"]["body"][:1000])
    else:
        reply = T[bot.session(key).language]["text_only"]
    url = f"https://graph.facebook.com/{os.getenv('WHATSAPP_API_VERSION', 'v27.0')}/{os.getenv('WHATSAPP_PHONE_NUMBER_ID')}/messages"
    payload = {"messaging_product": "whatsapp", "recipient_type": "individual", "type": "text",
               "text": {"body": reply[:4096]}} | ({"to": phone} if phone else {"recipient": user_id})
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(url, json=payload, headers={"Authorization": f"Bearer {os.getenv('WHATSAPP_TOKEN')}"})
        if response.is_error:
            log.error("WhatsApp не принял ответ: %s %s", response.status_code, response.text[:300])
    except httpx.HTTPError as error:
        log.error("WhatsApp недоступен: %s", type(error).__name__)