"""Сервер: веб-чат для жюри и webhook WhatsApp Cloud API. Логика у обоих одна, в dialog.py.

Запуск: uvicorn bot.server:app --port 8000
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from .dialog import Bot
from .guard import BodyLimit, Limit, address, protect
from .nlu import Gemini
from .store import Store
from .texts import T
from .whatsapp_check import SANDBOX, check, connect_sandbox, graph_error, sandbox_secret

load_dotenv()
logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("server")

@asynccontextmanager
async def warm_up(_):
    """Первый запрос к Gemini самый долгий, поэтому делаем его при запуске, а не при первом госте."""
    tasks = [asyncio.create_task(check(whatsapp_last)), asyncio.create_task(connect_sandbox(whatsapp_last))]
    if bot.gemini.client is not None:
        tasks.append(asyncio.create_task(bot.gemini.call(bot.gemini.models[0], "Сообщение гостя: плов")))
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(lifespan=warm_up, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(BodyLimit)
app.middleware("http")(protect)
chat_limit = Limit(60, 60)                         # сообщений в минуту с одного адреса: хватает нескольким людям за одним Wi-Fi
login_limit = Limit(10, 15 * 60)                   # неверных паролей за 15 минут
bot = Bot(Gemini(), Store())
WHATSAPP = ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN")
whatsapp_last: dict[str, str] = {}                 # чем кончились последние события, видно в /operator/health (без номеров и текстов)
seen: OrderedDict[str, None] = OrderedDict()       # Meta может прислать одно сообщение несколько раз


@app.exception_handler(RequestValidationError)
async def bad_request(*_):
    """Не повторяем присланное в ответе: битый символ в нём ломал сам ответ."""
    return JSONResponse({"detail": "неверный запрос"}, 422)


class ChatIn(BaseModel):
    session: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")
    text: str = Field(min_length=1, max_length=1000)


@app.get("/")
def page():
    return FileResponse(Path(__file__).parent / "chat.html")


@app.get("/privacy")
@app.get("/terms")
def privacy_page():
    """Meta требует эту страницу, чтобы опубликовать приложение WhatsApp."""
    return FileResponse(Path(__file__).parent / "privacy.html")


@app.get("/health")
def health():
    return {"ok": True}                            # посторонним достаточно знать, что сайт работает


def diagnostics() -> dict:
    return {"ok": True, "gemini": bot.gemini.client is not None, "models": bot.gemini.status, "whatsapp": bool(os.getenv("WHATSAPP_TOKEN")),
            "whatsapp_missing": [n for n in WHATSAPP if not os.getenv(n)], "whatsapp_last": whatsapp_last}


@app.post("/api/chat")
async def chat(message: ChatIn, request: Request):
    who = address(request)
    if chat_limit.full(who):
        raise HTTPException(429, "Слишком много сообщений, подождите минуту")
    chat_limit.add(who)
    return {"reply": await bot.handle("web:" + message.session, message.text)}


# --- панель оператора: логин любой, пароль из .env ---
def operator(request: Request, given: HTTPBasicCredentials = Depends(HTTPBasic())):
    password, who = os.getenv("OPERATOR_PASSWORD", ""), address(request)
    if login_limit.full(who):
        raise HTTPException(429, "Слишком много неверных паролей, подождите 15 минут")
    if request.method != "GET" and request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(403)                   # менять заказы можно только с нашей страницы
    if not password or not secrets.compare_digest(given.password.encode(), password.encode()):
        login_limit.add(who)
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


class StatusIn(BaseModel):
    status: str


@app.get("/operator", dependencies=[Depends(operator)])
def operator_page():
    return FileResponse(Path(__file__).parent / "operator.html")


@app.get("/operator/health", dependencies=[Depends(operator)])
def operator_health():
    return diagnostics()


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
        whatsapp_last["webhook"] = "подтверждён"
        return PlainTextResponse(q.get("hub.challenge", ""))
    whatsapp_last["webhook"] = "не совпал WHATSAPP_VERIFY_TOKEN"
    return Response(status_code=403)


def signature_ok(body: bytes, header: str) -> bool:
    secret = os.getenv("WHATSAPP_APP_SECRET", "")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(secret) and hmac.compare_digest(header.encode(), expected.encode())


@app.post("/webhook")
async def receive(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not signature_ok(body, request.headers.get("X-Hub-Signature-256", "")):
        whatsapp_last["входящее"] = "подпись не сошлась, проверьте WHATSAPP_APP_SECRET"
        return Response(status_code=403)
    whatsapp_last["событие"] = f"{datetime.now(timezone.utc):%H:%M:%S} UTC"          # любое событие от Meta с верной подписью
    accept(body, background)
    return Response(status_code=200)               # отвечаем сразу, иначе Meta пришлёт сообщение повторно


@app.post("/webhook/360dialog/{secret}")
async def receive_sandbox(secret: str, request: Request, background: BackgroundTasks):
    """Тестовая песочница 360dialog: формат сообщений такой же, как у Meta."""
    expected = sandbox_secret()
    if not expected or not hmac.compare_digest(secret.encode(), expected.encode()):
        return Response(status_code=404)
    accept(await request.body(), background, sandbox=True)
    return Response(status_code=200)


def accept(body: bytes, background: BackgroundTasks, sandbox: bool = False) -> None:
    for entry in json.loads(body).get("entry", []):
        for change in entry.get("changes", []):
            for status in change.get("value", {}).get("statuses", []):        # sent, delivered, read или failed с кодом ошибки
                codes = ", ".join(str(e.get("code")) for e in status.get("errors", []))
                whatsapp_last["доставка"] = f"{status.get('status')} {codes}".strip()
            for message in change.get("value", {}).get("messages", []):
                if message.get("id") in seen:
                    continue
                seen[message.get("id")] = None
                whatsapp_last["входящее"] = "получено"
                whatsapp_last.pop("доставка", None)
                while len(seen) > 10_000:
                    seen.popitem(last=False)
                background.add_task(answer, message, sandbox)


async def answer(message: dict, sandbox: bool = False) -> None:
    phone, user_id = message.get("from"), message.get("from_user_id")
    key = "wa:" + str(phone or user_id)
    if message.get("type") == "text":
        reply = await bot.handle(key, message["text"]["body"][:1000])
    else:
        reply = T[bot.session(key).language]["text_only"]
    url = f"https://graph.facebook.com/{os.getenv('WHATSAPP_API_VERSION', 'v27.0')}/{os.getenv('WHATSAPP_PHONE_NUMBER_ID')}/messages"
    headers = {"Authorization": f"Bearer {os.getenv('WHATSAPP_TOKEN')}"}
    if sandbox:
        url, headers = SANDBOX + "messages", {"D360-API-KEY": os.getenv("D360_API_KEY", "")}
    payload = {"messaging_product": "whatsapp", "recipient_type": "individual", "type": "text",
               "text": {"body": reply[:4096]}} | ({"to": phone} if phone else {"recipient": user_id})
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(url, json=payload, headers=headers)
            whatsapp_last["ответ"] = "отправлен"
            if not sandbox and response.is_error and "131030" in graph_error(response) and re.fullmatch(r"7\d{10}", phone or ""):
                # Номер не в списке получателей. Кабинет Meta может хранить номера на +7 с лишней восьмёркой: пробуем и так.
                response = await client.post(url, json=payload | {"to": "78" + phone[1:]}, headers=headers)
                whatsapp_last["ответ"] = "отправлен (номер с 8)"
        if response.is_error:
            whatsapp_last["ответ"] = graph_error(response)
            log.error("WhatsApp не принял ответ: %s %s", response.status_code, response.text[:300])
    except httpx.HTTPError as error:
        log.error("WhatsApp недоступен: %s", type(error).__name__)