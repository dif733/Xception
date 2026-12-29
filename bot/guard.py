"""Защита сервера: ограничение частоты запросов, размер запроса и заголовки безопасности."""
import time
from collections import OrderedDict, deque

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

MAX_BODY = 256 * 1024                    # сообщения гостей и WhatsApp намного меньше
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                               "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",           # панель нельзя спрятать внутри чужого сайта
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
}


class Limit:
    """Не больше count событий за seconds секунд с одного адреса. Хранится в памяти."""

    def __init__(self, count: int, seconds: int, max_keys: int = 10_000):
        self.count, self.seconds, self.max_keys = count, seconds, max_keys
        self.times: OrderedDict[str, deque] = OrderedDict()

    def full(self, key: str) -> bool:
        times = self.times.get(key, deque())
        while times and times[0] <= time.monotonic() - self.seconds:
            times.popleft()
        return len(times) >= self.count

    def add(self, key: str) -> None:
        self.times.setdefault(key, deque(maxlen=self.count)).append(time.monotonic())
        self.times.move_to_end(key)
        while len(self.times) > self.max_keys:
            self.times.popitem(last=False)


def address(request: Request) -> str:
    """Адрес посетителя. На Render его ставит Cloudflare, и подделать этот заголовок снаружи нельзя."""
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")


class BodyLimit:
    """Считает, сколько байт пришло на самом деле: размер в заголовке можно не указать."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        size = 0

        async def counted():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > MAX_BODY:
                raise HTTPException(413)
            return message

        await self.app(scope, counted, send)


async def protect(request: Request, call_next):
    size = request.headers.get("content-length", "0")
    if not size.isdigit() or int(size) > MAX_BODY:
        response = JSONResponse({"detail": "слишком большой запрос"}, 413)
    else:
        response = await call_next(request)
    response.headers.update(HEADERS)
    if "operator" in request.url.path:
        response.headers["Cache-Control"] = "no-store"      # заказы не остаются в памяти браузера
    return response
