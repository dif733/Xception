"""Самопроверка WhatsApp при запуске: действует ли токен, верен ли секрет, подписано ли приложение на аккаунт.

Результат виден в /operator/health. Ключи, номера и ID туда не попадают.
"""
import hashlib
import os
from datetime import datetime, timedelta, timezone

import httpx


class GraphError(Exception):
    pass


def graph_error(response) -> str:
    """Код ошибки Meta без текста: 190 это истёкший токен, 131030 это номер не в списке получателей."""
    try:
        return f"ошибка {response.status_code}, код Meta {response.json()['error']['code']}"
    except (ValueError, KeyError, TypeError):
        return f"ошибка {response.status_code}"


SANDBOX = "https://waba-sandbox.360dialog.io/v1/"


def sandbox_secret() -> str:
    """Песочница 360dialog не подписывает сообщения, поэтому адрес webhook содержит секрет, известный только ей и нам."""
    key = os.getenv("D360_API_KEY", "")
    return hashlib.sha256(b"webhook:" + key.encode()).hexdigest()[:40] if key else ""


async def connect_sandbox(report: dict[str, str]) -> None:
    """Сообщает песочнице адрес нашего webhook. Адрес сайта Render кладёт в RENDER_EXTERNAL_URL сам."""
    key, site = os.getenv("D360_API_KEY", ""), os.getenv("RENDER_EXTERNAL_URL", "")
    if not key:
        return
    if not site.startswith("https://"):
        report["песочница"] = "нет адреса сайта"
        return
    target = {"url": f"{site.rstrip('/')}/webhook/360dialog/{sandbox_secret()}"}
    try:
        async with httpx.AsyncClient(timeout=15, headers={"D360-API-KEY": key}) as client:
            response = await client.request("POST", SANDBOX + "configs/webhook", json=target)
        report["песочница"] = graph_error(response) if response.is_error else "подключена"
    except httpx.HTTPError as error:
        report["песочница"] = f"не проверено ({type(error).__name__})"


async def check(report: dict[str, str]) -> None:
    token, phone_id = os.getenv("WHATSAPP_TOKEN", ""), os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    if not token or not phone_id:
        return
    base = f"https://graph.facebook.com/{os.getenv('WHATSAPP_API_VERSION', 'v27.0')}/"
    async with httpx.AsyncClient(timeout=15, headers={"Authorization": f"Bearer {token}"}) as client:

        async def call(method: str, path: str, **options) -> dict:
            response = await client.request(method, base + path, **options)
            if response.is_error:
                raise GraphError(graph_error(response))
            return response.json()

        step = "токен"
        try:
            info = (await call("GET", "debug_token", params={"input_token": token}))["data"]
            if not info.get("is_valid"):
                report[step] = "не действует, создайте новый"
                return
            ends = info.get("expires_at")
            report[step] = f"действует до {datetime.fromtimestamp(ends, timezone(timedelta(hours=5))):%d.%m %H:%M}" if ends else "действует без срока"
            missing = [s for s in ("whatsapp_business_messaging", "whatsapp_business_management") if s not in info.get("scopes", [])]
            if missing:
                report["права токена"] = "не хватает: " + ", ".join(missing)

            step = "секрет"
            app_token = f"{info['app_id']}|{os.getenv('WHATSAPP_APP_SECRET', '')}"
            try:
                await call("GET", "debug_token", params={"input_token": token}, headers={"Authorization": f"Bearer {app_token}"})
                report[step] = "верный"
            except GraphError as error:
                report[step] = f"не подошёл ({error})"

            # Аккаунт WhatsApp ищем среди доступных токену: нужен тот, которому принадлежит наш номер
            step = "номер"
            accounts = [os.getenv("WHATSAPP_BUSINESS_ACCOUNT_ID", "")] + [str(i) for g in info.get("granular_scopes", []) if g["scope"].startswith("whatsapp") for i in g.get("target_ids") or []]
            for account in dict.fromkeys(filter(None, accounts)):
                try:
                    phones = (await call("GET", f"{account}/phone_numbers"))["data"]
                except GraphError as error:
                    report[step] = str(error)
                    continue
                if any(p["id"] == phone_id for p in phones):
                    report[step] = "найден"
                    break
            else:
                report.setdefault(step, "не найден: проверьте WHATSAPP_PHONE_NUMBER_ID или добавьте WHATSAPP_BUSINESS_ACCOUNT_ID")
                return

            step = "подписка"
            before = (await call("GET", f"{account}/subscribed_apps"))["data"]
            if info["app_id"] in str(before):
                report[step] = "была"
            else:
                await call("POST", f"{account}/subscribed_apps")
                report[step] = "добавлена при запуске"
        except GraphError as error:
            report[step] = str(error)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as error:
            report[step] = f"не проверено ({type(error).__name__})"
