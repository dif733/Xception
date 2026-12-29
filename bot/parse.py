"""Разбор сообщения без языковой модели: бюджет, люди, время, острота, доставка.

Нужен по двум причинам: бот продолжает работать, если лимит модели кончился,
и числа из текста можно сверить с тем, что вернула модель.
"""
import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta

_FOLD = str.maketrans("әғқңөұүіһё", "агкноууихе")


def fold(text: str) -> str:
    """Приводит «екі адамға» и «еки адамга» к одному виду. Все шаблоны ниже в этом виде."""
    text = text.lower().replace("\u00a0", " ").replace("\u202f", " ").translate(_FOLD)
    return re.sub(r"\s+", " ", text).strip()


# --- люди ---------------------------------------------------------------
# «төрт» (4) после fold совпадает с «торт», «он» (10) с местоимением,
# поэтому казахские числа считаются людьми только рядом с «адам» / «киси».
_RU = {"один": 1, "одного": 1, "одному": 1, "одной": 1, "два": 2, "двое": 2, "двоих": 2, "двух": 2,
       "три": 3, "трое": 3, "троих": 3, "трех": 3, "четыре": 4, "четверо": 4, "четверых": 4, "четырех": 4,
       "пять": 5, "пяти": 5, "шести": 6, "семи": 7, "восьми": 8, "девяти": 9, "десяти": 10, "двенадцати": 12, "пятнадцати": 15, "двадцати": 20,
       "пятеро": 5, "пятерых": 5, "шесть": 6, "шестеро": 6, "шестерых": 6, "семь": 7, "семеро": 7,
       "семерых": 7, "восемь": 8, "девять": 9, "десять": 10, "десятерых": 10, "двенадцать": 12}
_KZ = {"бир": 1, "еки": 2, "уш": 3, "торт": 4, "бес": 5, "алты": 6, "жети": 7, "сегиз": 8, "тогыз": 9, "он": 10}
_KZ_GROUP = {"екеумиз": 2, "ушеумиз": 3, "тортеумиз": 4, "бесеумиз": 5, "алтаумиз": 6, "жетеумиз": 7}
_TOGETHER = {"вдвоем": 2, "втроем": 3, "вчетвером": 4, "впятером": 5, "вшестером": 6}
_COLLECTIVE = "двое|двоих|трое|троих|четверо|четверых|пятеро|пятерых|шестеро|шестерых|семеро|семерых|десятерых"


def _alt(words) -> str:
    return "|".join(sorted(words, key=len, reverse=True))


_N = rf"(?:\d{{1,3}}\s*(?:-|–|или)\s*)?(\d{{1,3}}|{_alt(_RU)})"
_ADULTS = re.compile(rf"\b{_N} (?:взросл\w*|улкен\w*)")
_KIDS = re.compile(rf"\b{_N} (?:дет\w+|ребен\w+|бала\w*)")
_PEOPLE = [
    re.compile(rf"\b{_N}\s*(?:-?х\s*)?(?:человек\w*|чел\b|персон\w*|гост\w+)"),
    re.compile(rf"\b(\d{{1,3}}|{_alt(_KZ)})\s*(?:адам|киси)\w*"),
    re.compile(rf"\bнас (?:будет |всего )?{_N}\b(?! ?(?:тыс|тг|тенге|₸|\d))"),
    re.compile(rf"\b({_COLLECTIVE})\b"),
    re.compile(r"\b(?:на|для|мне) (одного|одному|одной)\b"),
]


def _num(word: str) -> int:
    return int(word) if word.isdigit() else _RU.get(word) or _KZ[word]


def people(text: str) -> int | None:
    t = fold(text)
    adults, kids = _ADULTS.search(t), _KIDS.search(t)
    if adults and kids:
        return _num(adults[1]) + _num(kids[1])
    for word, count in (_KZ_GROUP | _TOGETHER).items():
        if re.search(rf"\b{word}\b", t):
            return count
    if re.search(r"\bя (?:буду |тут )?(?:один|одна)\b|^(?:один|одна)$|\bтолько (?:я|мне|себе)\b|\bжалгызбын\b", t):
        return 1
    for pattern in _PEOPLE:
        if (m := pattern.search(t)) and _num(m[1]) > 0:
            return _num(m[1])
    return None


# --- бюджет -------------------------------------------------------------
_MONEY = re.compile(
    r"(?P<pre>\b(?:до|бюджет\w*|на|за|около|максимум|не (?:больше|дороже))\s*[:\-–]?\s*)?"
    r"(?<![\d:.,])(?P<num>\d{1,3}(?:[ .,]\d{3})+(?!\d)|\d+(?:[.,]\d+)?)(?![\d:])"
    r"(?P<mult>к\b|k\b|\s*(?:тыс\w*|мын\w*))?"
    r"(?P<cur>\s*(?:₸|тг\b|тенге\w*|kzt\b))?"
    r"(?P<post>\s*дейин)?")
_PER_PERSON = re.compile(r"\b(?:на|с) (?:человека|каждого|персону)\b|\bкаждому\b|\b(?:адам|киси) басына\b|\bар адамга\b")


@dataclass(frozen=True)
class Budget:
    amount: int
    per_person: bool


def budget(text: str) -> Budget | None:
    t = fold(text)
    for m in _MONEY.finditer(t):
        raw = m["num"]
        grouped = re.fullmatch(r"\d{1,3}(?:[ .,]\d{3})+", raw)
        value = float(re.sub(r"[ .,]", "", raw) if grouped else raw.replace(",", "."))
        if m["mult"]:
            value *= 1000
        if value > 100_000_000:                    # это не бюджет, а случайный набор цифр
            continue
        # Голое число считаем деньгами, только если оно похоже на сумму и рядом есть «до», «бюджет», «дейін»
        if m["mult"] or m["cur"] or ((m["pre"] or m["post"]) and value >= 500):
            return Budget(round(value), bool(_PER_PERSON.search(t)))
    return None


# --- острота ------------------------------------------------------------
_HOT = r"остр(?:ый|ое|ая|ые|ого|ой|ую|ым|ых|о|ее|енько\w*)\b"
_NOT_SPICY = re.compile(
    rf"\b(?:не|без|ни)\s?(?:очень |слишком |сильно |люблю |хочу |хотим |надо |ем )*{_HOT}"
    rf"|{_HOT} (?:емес|не (?:надо|нужно|хочу|хотим|люблю|ем|едим))|\bа[щш]+ы(?:сыз| емес| болмасын)")
_SPICY = re.compile(rf"\b(?:по)?{_HOT}|\bа(?:щ|шш)ы\b")


def spicy(text: str) -> bool | None:
    """False: просят неострое, True: просят острое, None: не сказано или спрашивают «острое или нет»."""
    t = fold(text)
    if re.search(rf"{_HOT} или (?:не|нет)", t):
        return None
    if _NOT_SPICY.search(t):
        return False
    return True if _SPICY.search(t) else None


# --- способ получения и зона --------------------------------------------
def mode(text: str) -> str | None:
    t = fold(text)
    if re.search(r"самовывоз|\bзабер(?:у|ем)\b|\bсам[аи]? забер|алып кете|озим(?:из)? ал", t):
        return "pickup"
    if re.search(r"доставк|достав(?:ь|ит)|привез|курьер|жеткиз|акелип|акелини", t):
        return "delivery"
    return None


def zone(text: str) -> str | None:
    t = fold(text)
    if re.search(r"нур[- ]?сити|келешек|заречн|пригород|\bза город|кала сырт|каладан тыс", t):
        return "suburb"
    if re.search(r"\bпо городу|\bв (?:самом )?городе?\b|^город\b|\bв черте города|кала ишинде", t):
        return "city"
    return None


# --- время --------------------------------------------------------------
@dataclass(frozen=True)
class When:
    asap: bool
    at: datetime | None


_HALF = re.compile(r"через (?:полчаса|пол часа)|жарты сагаттан кейин")
_MINUTES = re.compile(r"через (\d{1,3}) ?мин|(\d{1,3}) ?минут\w* кейин")
_HOURS = re.compile(rf"через (?:(\d{{1,2}}|{_alt(_RU)}) )?час|(\d{{1,2}}|{_alt(_KZ)}) сагат\w* кейин")
_CLOCK = re.compile(
    r"(?P<kzpart>\b(?:кешки|туски|танг[ыи]|танертенги|тунги)\s+(?:сагат\s+)?)?"
    r"(?:(?<![\d:.])(?P<h>[01]?\d|2[0-4]):(?P<m>[0-5]\d)(?!\d)"
    r"|(?:\b(?:к|в|на|сагат)\s+|(?<=кешки )|(?<=туски )|(?<=танги )|(?<=тунги ))(?P<h2>[01]?\d|2[0-4])(?![\d:.,]|\s?\d)"
    r"(?=\s*(?:час|утра|вечера|дня|ночи|-?(?:ге|га|ке|ка|де|да)\b|[.,!?]|$)))"
    r"(?:\s*час\w*)?\s*(?P<part>утра|вечера|дня|ночи)?")
_DOT_TIME = re.compile(r"\b(к|в|на|сагат) ([01]?\d|2[0-3])\.([0-5]\d)(?![\d.])(?!\s*(?:₸|т[гы]|тенге|мын|к\b))")
_WORD_HOUR = re.compile(rf"\b(к|в) ({_alt(_RU)}|час)(?= (?:час|утра|вечера|дня|ночи))|\b(к|в) (час)\b")


def _day_shift(t: str) -> int | None:
    if re.search(r"послезавтра|бурсигуни", t):
        return 2
    if re.search(r"завтра\b|\bертен\b", t):
        return 1
    if re.search(r"сегодня|\bбугин\b", t):
        return 0
    return None


def when(text: str, now: datetime) -> When | None:
    t = fold(text)
    if _HALF.search(t):
        return When(False, now + timedelta(minutes=30))
    if m := _MINUTES.search(t):
        return When(False, now + timedelta(minutes=int(m[1] or m[2])))
    if m := _HOURS.search(t):
        return When(False, now + timedelta(hours=_num(m[1] or m[2] or "1")))
    t = _DOT_TIME.sub(r"\1 \2:\3", t)                  # «в 20.30»
    t = _WORD_HOUR.sub(lambda m: f"{m[1] or m[3]} {_RU.get(m[2] or m[4], 1)}", t)   # «в шесть вечера»
    if m := _CLOCK.search(t):
        hour, minute = int(m["h"] or m["h2"]), int(m["m"] or 0)
        part = (m["part"] or m["kzpart"] or "").strip()
        shift = _day_shift(t)
        if part.startswith(("вечера", "дня", "кешки", "туски")) and hour < 12:
            hour += 12
        day = datetime.combine(now.date(), time()) + timedelta(days=shift or 0)
        at = day + timedelta(hours=hour, minutes=minute)
        if shift is None and at < now:
            if not part and not m["h"] and hour < 12 and at + timedelta(hours=12) >= now:
                at += timedelta(hours=12)              # «к 7» днём означает 19:00
            elif part in ("утра", "ночи") or part.startswith(("тан", "тунг")) or now - at > timedelta(hours=12):
                at += timedelta(days=1)                # «к 00:30» поздно вечером
        return When(False, at)
    if re.search(r"\bсейчас\b|как можно (?:скорее|быстрее)|побыстрее|\bсрочно|\bказир\b|\bтезирек\b|\bтез\b", t):
        return When(True, None)
    return None


# --- ответы и данные заказа ---------------------------------------------
_YES = re.compile(r"^(?:ну )?(?:да\b|ага\b|угу\b|ок\b|окей\b|ok\b|yes\b|хорошо|давай(?:те)?\b|оформля|подходит|подойдет|подтвержда|верно|все (?:верно|правильно|так)|соглас|закаж|заказыва|бер(?:у|ем)\b|конечно|добав(?:ь|ьте|ляй|ляйте)\b|можно\b|супер|отлично|годится|иа\b|ия\b|жарайды|болады|макул|дурыс|жаксы|келис|косы)")
_NO = re.compile(r"^(?:нет\b|не (?:надо|нужно|хочу|стоит|подходит|буду)|неа\b|спасибо,? (?:нет|не надо)|без (?:этого|добавок)|отказ|жок\b|керек емес|кажет? емес|кажети жок)")


def answer(text: str) -> bool | None:
    t = fold(text)
    return False if _NO.search(t) else True if _YES.search(t) else None


def payment(text: str) -> str | None:
    t = fold(text)
    if re.search(r"каспи|kaspi", t):
        return "kaspi"
    if re.search(r"налич|нал\b|колма", t):
        return "cash"
    return "card" if re.search(r"\bкарт(?:ой|а|у|ы|очк\w*|амен)\b", t) else None


_PLACE = r"(?:ул\.?|улиц[аеы]|пр\.|просп\.?|проспект\w*|пр-т|мкр\.?|микрорайон\w*|пер\.|переулок|көшесі|көше|мөлтек ауданы|дом|үй|кв\.?|квартира)"
_ADDRESS = re.compile(rf"(?:[\w-]+\s+(?:көшесі|даңғылы|kөше)\s*\d+\w?(?:,\s*\d+\s*(?:пәтер|үй))?|\b{_PLACE}\s*[^,;\n?]{{1,40}}(?:,\s*(?:{_PLACE}|подъезд|этаж|д\.)?\s*\d+\w?)*)", re.I)
_NOISE = re.compile(r"\b(?:к|в|на)\s+\d{1,2}[:.]\d{2}\b|\b(?:оплат\w*|налич\w*|карт(?:ой|а|у|ы)|каспи|kaspi|доставк\w*|доставить|по городу|за город\w*|в городе|адрес|как можно скорее|сейчас|пожалуйста|қаспи|жеткізу)\b\s*:?", re.I)


def hide_address(text: str) -> str:
    """Адрес не отправляем в языковую модель."""
    return _ADDRESS.sub("[адрес]", text)


def address(text: str, asked: bool) -> str | None:
    """asked=True: бот только что спросил адрес, поэтому верим и строке без слова «улица»."""
    if "?" in text:
        return None
    if not asked:
        m = _ADDRESS.search(text)
        return m[0].strip(" ,.;") if m and re.search(r"\d", m[0]) else None
    rest = re.sub(r"\s*,(?:\s*,)+", ",", _NOISE.sub(" ", text))
    rest = re.sub(r"\s+", " ", rest).strip(" ,.;")
    letters = len(re.findall(r"[^\W\d_]", rest))
    return rest[:200] if letters >= 3 and (re.search(r"\d", rest) or _ADDRESS.search(rest)) else None
