"""Правила времени и доставки. Здесь нет языковой модели: только код и цифры из условия."""
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

AKTOBE = timezone(timedelta(hours=5))
LEAD = timedelta(minutes=60)             # минимум на приготовление и доставку
COURIER_OPEN = "10:00"
COURIER_CLOSE = "24:00"
COURIER_FEE_FROM = 600
FREE_DELIVERY_FROM = {"city": 7_000, "suburb": 15_000}


def now_aktobe() -> datetime:
    """Время Актобе без tzinfo: сервер может стоять в любой стране."""
    return datetime.now(AKTOBE).replace(tzinfo=None)


def _at(day: datetime, hhmm: str) -> datetime:
    hours, minutes = map(int, hhmm.split(":"))
    return day + timedelta(hours=hours, minutes=minutes)


def _window(branch: dict, day: datetime) -> tuple[datetime, datetime]:
    start, end = _at(day, branch["open"]), _at(day, branch["close"])
    if end <= start:                     # закрытие после полуночи, например 02:00
        end += timedelta(days=1)
    return start, end


def _ceil5(t: datetime) -> datetime:
    extra = timedelta(minutes=t.minute % 5, seconds=t.second, microseconds=t.microsecond)
    return t if not extra else t - extra + timedelta(minutes=5)


def is_open(branch: dict, now: datetime) -> bool:
    today = datetime.combine(now.date(), time())
    for day in (today - timedelta(days=1), today):   # вчерашняя смена может идти до 02:00
        start, end = _window(branch, day)
        if start <= now < end:
            return True
    return False


def first_slot(branch: dict, mode: str, now: datetime, not_before: datetime | None = None) -> datetime:
    """Ближайшее реальное время заказа. mode: 'delivery' или 'pickup'."""
    if mode not in ("delivery", "pickup"):
        raise ValueError(f"unknown mode: {mode}")
    base = datetime.combine(max(now, not_before or now).date(), time())
    first_day = min(base, datetime.combine(now.date(), time())) - timedelta(days=1)
    for offset in range((base - first_day).days + 3):
        day = first_day + timedelta(days=offset)
        opens, closes = _window(branch, day)
        earliest, latest = max(now, opens) + LEAD, closes
        if mode == "delivery":
            earliest = max(earliest, _at(day, COURIER_OPEN))
            latest = min(latest, _at(day, COURIER_CLOSE))
        if not_before and not_before >= earliest:
            slot = not_before
        else:
            slot = _ceil5(earliest)
        if slot <= latest:
            return slot
    raise RuntimeError("no slot found: check opening hours")


@dataclass(frozen=True)
class TimeCheck:
    ok: bool             # True: к запрошенному времени успеваем
    slot: datetime       # запрошенное время или ближайшее реальное


def check_time(branch: dict, mode: str, requested: datetime | None, now: datetime) -> TimeCheck:
    """requested=None означает «как можно скорее»."""
    slot = first_slot(branch, mode, now, requested)
    return TimeCheck(requested is None or slot == requested, slot)


@dataclass(frozen=True)
class DeliveryQuote:
    free: bool
    threshold: int
    missing: int         # сколько не хватает до бесплатной доставки
    fee_from: int        # 0, если бесплатно; иначе «от», точную цену называет оператор


def delivery_quote(total: int, zone: str) -> DeliveryQuote:
    """Порог считается отдельно для каждого ресторана в заказе."""
    threshold = FREE_DELIVERY_FROM[zone]
    missing = max(0, threshold - total)
    return DeliveryQuote(missing == 0, threshold, missing, COURIER_FEE_FROM if missing else 0)
