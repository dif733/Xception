"""Диалог: предложение -> корзина -> допродажа -> адрес, время, оплата -> оператор.

Модель сюда приносит только параметры (nlu.py). Что ответить и что посчитать, решает этот код,
а блюда и цены берутся из menu.py.
"""
import asyncio
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import menu, parse, rules
from .menu import RESTAURANTS, Item
from .nlu import Dish, Gemini, Result
from .select import Offer, Wish, cheapest, pool, propose, suits, upsell
from .store import Store
from .texts import T

Bags = dict[str, Counter]           # ресторан -> {блюдо: количество}
_DELETE = re.compile(r"\b(?:удали\w*|сотри\w*|стереть)\b.{0,20}\bданные\b|\bдерек\w*.{0,20}(?:жой|ошир)|\bdelete my data\b")
_CALORIES = re.compile(r"(?:сколько|какая|какой|канша|посчита|подсчита|скажи|узнать|покажи).{0,25}(?:калор|ккал|бжу|белк|углевод|жиров)|(?:калор\w*|ккал|бжу|белка)[^.!]{0,25}\?")
SOON = timedelta(minutes=80)        # если заказ можно выдать за это время, ресторан считаем открытым


@dataclass
class Session:
    guest: str = ""
    language: str = "ru"
    cuisines: list[str] = field(default_factory=list)
    restaurant: str | None = None
    dishes: list[Dish] = field(default_factory=list)
    course: str = "main"
    people: int | None = None
    budget: int | None = None
    per_person: bool = False
    spicy: bool | None = None
    light: bool = False                 # просят полегче: ПП, диета
    kids: bool = False
    exclude: list[str] = field(default_factory=list)
    allergies: list[str] = field(default_factory=list)
    mode: str | None = None
    zone: str | None = None
    address: str | None = None
    at: datetime | None = None          # время, на которое просят
    asap: bool = False
    payment: str | None = None
    offer: Bags = field(default_factory=dict)
    cart: Bags = field(default_factory=dict)
    skipped: set = field(default_factory=set)      # блюда из отклонённых предложений
    upsold: bool = False                           # допродажу уже предлагали
    extra: Item | None = None
    pending: str = ""                              # что бот спросил последним
    asked: set = field(default_factory=set)
    last_reply: str = ""
    last_delivery: str = ""             # условия доставки повторяем, только если они изменились
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def limit(self) -> int | None:
        return self.budget * (self.people or 1) if self.budget and self.per_person else self.budget

    def wish(self, tag: str | None = None) -> Wish:
        return Wish(self.people or 1, self.limit, self.spicy, self.kids, self.exclude + self.allergies, self.course, tag, self.light)


def money(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def total(bags: Bags) -> int:
    return sum(i.price * n for bag in bags.values() for i, n in bag.items())


def about(item: Item, limit: int = 85) -> str:
    """Коротко, что это за блюдо: первое предложение из базы, где назван хоть один продукт, без своих слов."""
    text = "" if item.mismatch or item.role == "drink" else item.composition or item.description
    sentences = re.split(r"(?<=[а-яё»)])[.!?]\s", text)
    text = next((x for x in sentences if menu.INGREDIENT.search(parse.fold(x))), sentences[0]).strip(" .!?")
    text = re.sub(r"\s*,\s*(?=[^\W\d])", ", ", text)          # «лапша,мясо» и «0,5 л»
    if len(text) > limit:
        text = text[:limit]
        text = text.rsplit("," if text.find(",") > 30 else " ", 1)[0]      # лучше целая часть фразы, чем обрывок
        if text.count("(") > text.count(")"):
            text = text.rsplit("(", 1)[0]
        text = text.rstrip(" ,.—–-") + "…"
    return text


def listing(s: Session, bags: Bags, details: bool = False) -> str:
    """Каждое блюдо с новой строки. details: добавить, что это за блюдо."""
    t, lines = T[s.language], []
    for bag in bags.values():
        for i, n in bag.items():
            lines.append("• " + t["each" if n > 1 else "single"].format(n=n, name=i.name, price=money(i.price)))
            if details and about(i):
                lines.append(f"({about(i)})")
    return "\n".join(lines)


def short(address: str) -> str:
    return re.sub(r", ул\. Маншук Маметовой, 4, 3 этаж|, 1 этаж", "", address)


class Bot:
    def __init__(self, gemini: Gemini, store: Store, clock=rules.now_aktobe, max_sessions: int = 5000):
        self.gemini, self.store, self.clock, self.max_sessions = gemini, store, clock, max_sessions
        self.sessions: dict[str, Session] = {}
        self.records: dict[str, list[tuple[str, int]]] = {}      # чьи это заказы и вопросы, до перезапуска

    def session(self, key: str) -> Session:
        s = self.sessions.pop(key, None) or Session(guest=label(key))
        self.sessions[key] = s
        while len(self.sessions) > self.max_sessions:
            self.sessions.pop(next(iter(self.sessions)))
        return s

    async def handle(self, key: str, text: str) -> str:
        text = text.encode("utf-8", "ignore").decode()      # половинки эмодзи нельзя ни сохранить, ни отправить
        s = self.session(key)
        async with s.lock:                          # два сообщения подряд обрабатываем по очереди
            now = self.clock()
            if _DELETE.search(parse.fold(text)):
                self.store.delete(self.records.pop(key, []))
                self.sessions.pop(key, None)
                return T["kk" if "дерек" in parse.fold(text) else "ru"]["deleted"]
            address = parse.address(text, asked=s.pending == "address")
            if address and s.pending == "address":
                r = Result(menu_free(self.gemini, text, now), parse_at(text, now), "code")
            else:
                last = s.last_reply.replace(s.address, "[адрес]") if s.address else s.last_reply
                r = await self.gemini.understand(text, now, last)
            known = set(s.allergies)
            reply = re.sub(r"(?<=\d) (?=\d{3}(?!\d)|₸)", "\u00a0", self.turn(s, r, text, address, now))   # цена не рвётся между строками
            if fresh := self.store.take_fresh():
                self.records.setdefault(key, []).extend(fresh)
            if (new := [a for a in s.allergies if a not in known]) and "ллерги" not in reply:
                reply = join(T[s.language]["allergy_noted"].format(foods=", ".join(new)), reply)
            s.last_reply = reply
            return reply

    # --- один ход диалога -------------------------------------------------
    def turn(self, s: Session, r: Result, text: str, address: str | None, now: datetime) -> str:
        p = r.params
        if len(text.split()) > 1 or p.language == "kk":
            s.language = p.language
        t = T[s.language]
        if p.intent == "reset" or (p.action == "cancel" and not p.dishes):
            language, guest, lock = s.language, s.guest, s.lock
            s.__init__(guest=guest, language=language, lock=lock)
            return t["hello" if p.intent == "reset" else "cancelled"]
        if p.intent == "manipulation":
            return t["manipulation" if re.search(r"скид|цен|бесплатн|жениль|женилд|промокод|%", parse.fold(text)) else "manipulation_role"]
        if p.intent == "operator":
            self.store.add_question(s.guest, text, now)
            return t["operator"]

        if _CALORIES.search(parse.fold(text)):              # в базе калорий нет, поэтому числа не называем
            self.store.add_question(s.guest, f"Калории: {text}", now)
            return t["calories"]

        # Ответы на прямой вопрос бота
        bare = text.strip()
        count = re.match(r"(\d{1,3})(?:\s*[,.;!]|\s*$|\s+(?:не|без|остр|ащы))", parse.fold(bare))      # «3, не острое»
        if count and s.pending in ("people", "cuisine") and p.people is None and 0 < int(count[1]) <= 500:
            p.people = int(count[1])
        if bare.isdigit() and s.pending == "time" and int(bare) <= 24:
            r = Result(p, parse_at(f"к {bare}", now), r.source)
        if s.pending == "spicy" and p.answer and p.spicy is None:
            p.spicy, p.answer = p.answer == "yes", None

        had_order = bool(s.offer or s.cart)
        if new := [a for a in p.allergies if a not in s.allergies]:
            self.store.add_question(s.guest, f"Аллергия ({', '.join(new)}): {text}", now)
        if p.action == "composition" or (asked_food(text) and not p.exclude):
            answer = self.composition(s, p.dishes, text, now)
            if answer:
                s.allergies += new
                return answer
        if info := self.info(s, p.restaurant, parse.fold(text), now):
            return info
        if s.pending in ("confirm", "fix") and not self.slots(r, address) and any(re.search(pattern, parse.fold(text)) for pattern, _ in FIELDS):
            return self.reopen(s, text, now)
        fresh = self.remember(s, r, address, had_order)
        if had_order and new:
            bad = [i.name for bag in (s.cart or s.offer).values() for i in bag if any(i.mentions(a) for a in new)]
            if bad:
                s.cart, s.offer, s.upsold = {}, {}, False
                s.dishes = [d for d in s.dishes if d in p.dishes]      # то же блюдо второй раз не предлагаем
                return join(t["allergy_cart"].format(name="», «".join(bad), foods=", ".join(new)), self.advise(s, now))
            if s.cart and not p.dishes:
                return self.next_step(s, now, t["allergy"].format(foods=", ".join(new)))
        if s.cart and fresh and p.action not in ("another", "cheaper"):                                # новый набор заменяет старый заказ, а не добавляется к нему
            s.cart, s.upsold = {}, False
        if p.action == "menu" and not p.dishes:
            return self.show_menu(s, p)
        if had_order and p.action in ("remove", "replace") and p.dishes:
            return self.remove(s, p, now)
        if had_order and p.action in ("another", "cheaper") and not (p.dishes or p.cuisines or p.restaurant):
            return self.another(s, p.action, now)

        if s.pending == "upsell" and s.extra and (p.answer or p.dishes):
            wanted = p.answer == "yes" or any(s.extra in menu.search(d.name, s.extra.rid).items for d in p.dishes)
            item, s.extra = s.extra, None
            if wanted:
                s.cart[item.rid][item] += 1
                p.dishes = [d for d in p.dishes if item not in menu.search(d.name, item.rid).items]
                if not p.dishes:
                    return self.next_step(s, now, t["added"].format(items=item.name))
            elif not p.dishes:
                return self.next_step(s, now)
        if s.offer and p.dishes and p.action == "add":
            self.accept(s)
        if s.cart and p.dishes and (p.action == "add" or s.pending in ("mode", "zone", "upsell", "address", "time", "payment", "confirm", "fix")):
            return self.add(s, p.dishes, now)

        if s.pending == "confirm" and p.answer == "yes" and not fresh:
            return self.submit(s, now)
        if s.pending == "confirm" and p.answer == "no" and not fresh and not self.slots(r, address):
            s.pending = "fix"
            return t["fix"]
        if s.pending == "fix" and not fresh and not self.slots(r, address):
            return self.reopen(s, text, now)
        if s.pending == "offer" and s.offer and not fresh:
            if p.answer == "yes" or (p.answer is None and self.slots(r, address)):
                self.accept(s)
                return self.next_step(s, now)
            if p.answer == "no":
                s.pending = "change"
                return t["change"]
        if s.pending == "change" and p.answer == "yes" and not fresh:
            return self.another(s, "another", now)
        if s.pending == "address" and not address and not fresh and not p.answer and not self.slots(r, address) and p.intent == "order":
            return join(t["other"], t["address"]) if "?" in text else t["address_more"]

        if fresh and s.offer and p.spicy is False and not (p.dishes or p.cuisines or p.restaurant or p.people or p.budget):
            if all(suits(i, s.wish()) for bag in s.offer.values() for i in bag):
                return self.mild(s)
        if fresh or (s.pending in ("people", "spicy", "cuisine") and p.intent == "order"):
            return self.advise(s, now)
        if s.cart:
            if p.intent in ("greeting", "thanks", "other"):
                return join(t["other"], s.last_reply) if p.intent == "other" and s.last_reply != t["other"] else self.next_step(s, now)
            return self.next_step(s, now)
        if s.offer:
            return join(t["other"] if p.intent == "other" else "", t["left"].format(items=listing(s, s.offer), total=money(total(s.offer))), t["yes_hint"])
        if p.intent in ("greeting", "thanks", "other"):
            return t["hello" if p.intent == "greeting" else p.intent]
        return self.advise(s, now)

    def slots(self, r: Result, address: str | None) -> bool:
        return bool(r.at or r.params.asap or address or r.params.mode or r.params.zone or r.params.payment)

    def remember(self, s: Session, r: Result, address: str | None, had_order: bool) -> bool:
        """Запоминает параметры. True, если изменилось то, от чего зависит набор блюд."""
        p = r.params
        adding = p.action in ("add", "remove", "replace") and had_order
        topic = bool(p.cuisines or p.restaurant or p.course or (p.kids and not s.kids)) and not adding
        fresh = topic or bool(p.dishes and not adding and not s.cart)
        if fresh and (p.dishes or topic):
            if p.dishes or p.cuisines or p.course or p.kids:
                s.restaurant = p.restaurant
                s.cuisines, s.dishes, s.course = list(p.cuisines), list(p.dishes), p.course or "main"
                s.kids = p.kids
            else:
                s.restaurant = p.restaurant
            s.skipped = set()
            if s.cart and not p.dishes:             # новый запрос вместо старого заказа
                s.cart, s.upsold = {}, False
            if s.course == "main" and "breakfast" in s.cuisines:
                s.course = "breakfast"
            elif s.course == "main" and s.cuisines == ["coffee"]:
                s.course = "drink"
            elif s.course == "main" and s.cuisines == ["bakery"]:
                s.course = "dessert"
        if p.people and p.people != s.people:
            if had_order and p.budget is None:
                s.budget = None                     # бюджет на двоих не годится для шестерых
            s.people, fresh = p.people, True
        if p.budget and (p.budget, p.budget_per_person) != (s.budget, s.per_person):
            s.budget, s.per_person, fresh = p.budget, p.budget_per_person, True
        if p.spicy is not None and p.spicy != s.spicy:
            s.spicy, fresh = p.spicy, True
        if p.light and not s.light:
            s.light, fresh = True, True
            if not p.dishes:
                s.dishes = []                       # «я на ПП» после плова: ищем заново, а не тот же плов
        elif topic and s.light and (s.course == "dessert" or {"fastfood", "bakery"} & set(p.cuisines)):
            s.light = False
        for name in ("exclude", "allergies"):
            new = [w for w in getattr(p, name) if w not in getattr(s, name)]
            if new:
                getattr(s, name).extend(new)
                fresh = True
        if p.mode and p.mode != s.mode:
            s.mode = p.mode
        if p.zone:
            s.zone = p.zone
        if address:
            s.address, s.mode = address, s.mode or "delivery"
        if p.zone and not p.mode and not s.mode:
            s.mode = "delivery"
        if p.payment:
            s.payment = p.payment
        if r.at:
            s.at, s.asap = r.at, False
        elif p.asap:
            s.at, s.asap = None, True
        if s.pending == "time" and p.answer == "yes" and not r.at:
            s.asap = True
        return fresh

    # --- время ------------------------------------------------------------
    def slot(self, rids, mode: str | None, at: datetime | None, now: datetime) -> datetime:
        """Ближайшее время, когда успевают все рестораны заказа."""
        when = at
        for _ in range(12):
            slots = [min(rules.first_slot(b, mode or "delivery", now, when) for b in RESTAURANTS[rid]["branches"]) for rid in rids]
            if when is not None and max(slots) == when:
                return when
            if min(slots) == max(slots):
                return slots[0]
            when = max(slots)
        return when

    def available(self, s: Session, rid: str, now: datetime) -> bool:
        slot = self.slot([rid], s.mode or "pickup", s.at, now)
        return slot == s.at if s.at else slot - now <= SOON

    def show(self, s: Session, moment: datetime, now: datetime) -> str:
        t = T[s.language]
        return moment.strftime(t["today"] if moment.date() == now.date() else t["day"])

    def time_note(self, s: Session, rids, now: datetime) -> str:
        """Если к названному времени не успеть, говорим об этом сразу и ставим ближайшее реальное."""
        t = T[s.language]
        if s.at:
            slot = self.slot(rids, s.mode, s.at, now)
            if slot != s.at:
                note = t["late"].format(asked=self.show(s, s.at, now), slot=self.show(s, slot, now))
                s.at = slot
                return note
        return ""

    def branch(self, s: Session, rid: str, now: datetime) -> dict:
        return min(RESTAURANTS[rid]["branches"], key=lambda b: rules.first_slot(b, s.mode or "pickup", now, s.at))

    # --- подбор -----------------------------------------------------------
    def advise(self, s: Session, now: datetime) -> str:
        t = T[s.language]
        late = ""
        if s.at and not any(self.available(s, rid, now) for rid in RESTAURANTS):
            late = self.time_note(s, list(RESTAURANTS)[:3] if not s.restaurant else [s.restaurant], now)
        if s.dishes:
            return join(late, self.advise_dishes(s, now))
        vague = not (s.cuisines or s.restaurant or s.kids or s.course != "main")
        known = s.people or s.budget or s.spicy is not None or s.exclude or s.allergies or s.light
        if vague and not known and "cuisine" not in s.asked:
            s.asked.add("cuisine")
            s.pending = "cuisine"
            return join(late, t["cuisine"])
        if s.limit and s.people and not s.restaurant and self.floor(s) > s.limit:      # «троих на 500 ₸»: уточнять бесполезно
            return join(late, self.too_cheap(s, self.candidates(s), now, []))
        questions = [q for q, need in (("people", s.people is None), ("spicy", vague and s.spicy is None)) if need and q not in s.asked]
        if questions:
            s.asked.update(questions)
            s.pending = questions[0]
            return join(late, *(t[q] for q in questions))
        for tag in s.cuisines:
            self.store.event("cuisine", tag, now)
        return join(late, self.advise_restaurant(s, now, vague))

    def floor(self, s: Session) -> int:
        """Самая низкая цена, за которую вообще можно накормить всех."""
        return min((o.total for rid, tag in self.candidates(s) if (o := cheapest(rid, s.wish(tag)))), default=0)

    def candidates(self, s: Session) -> list[tuple[str, str | None]]:
        if s.restaurant:
            return [(s.restaurant, None)]
        if s.cuisines:
            pairs = [(rid, tag) for tag in s.cuisines for rid, _ in menu.CUISINES[tag]]
            return list({rid: (rid, tag) for rid, tag in reversed(pairs)}.values())[::-1]
        if s.kids:
            return [(rid, None) for rid, _ in menu.CUISINES["family"]]
        if s.course in ("dessert", "breakfast"):
            tag = "bakery" if s.course == "dessert" else "breakfast"
            return [(rid, None) for rid, _ in menu.CUISINES[tag]]
        return [(rid, None) for rid in RESTAURANTS]

    def advise_restaurant(self, s: Session, now: datetime, vague: bool) -> str:
        t, lines = T[s.language], []
        everyone = self.candidates(s)
        is_open = [(rid, tag) for rid, tag in everyone if self.available(s, rid, now)]
        shown = is_open or everyone
        if is_open and everyone[0] not in is_open and not vague:
            lines.append(t["closed"].format(name=RESTAURANTS[everyone[0][0]]["name"]))
        skip = frozenset(s.skipped)
        offers = [o for rid, tag in shown if (o := propose(rid, s.wish(tag), skip))]
        if not offers and s.skipped:
            return t["no_more"]
        if not offers:
            return self.too_cheap(s, shown, now, lines)
        if vague or not (s.cuisines or s.restaurant):
            offers.sort(key=lambda o: -o.score)
        best = offers[0]
        if not is_open:
            slot = self.slot([best.rid], s.mode, s.at, now)
            lines.append(t["preorder"].format(name=RESTAURANTS[best.rid]["name"], slot=self.show(s, slot, now)) if not vague
                         else t["closed_all"].format(slot=self.show(s, slot, now)))
            s.at = s.at and slot
        why = t["why_kids"] if s.kids else t["why_budget"] if vague else ""
        alt = next((o for o in offers[1:] if o.rid != best.rid), None)
        # Для компании назовём и большое блюдо на всех, если оно есть
        big = [i for i in pool(best.rid, s.wish(dict(shown)[best.rid])) if s.people and s.people >= 4 and 0.6 * s.people <= i.serves <= s.people
               and i not in best.items and (not s.limit or i.price <= s.limit)]
        return self.present(s, {best.rid: best.items}, now, lines, why, alt, big[:2], approx=best.approx)

    def too_cheap(self, s: Session, shown, now: datetime, lines: list[str]) -> str:
        """Бюджета не хватает: честно говорим и показываем настоящий минимум."""
        t = T[s.language]
        w = s.wish()
        options = [o for rid, tag in shown if (o := cheapest(rid, s.wish(tag)))]
        if not options:
            s.pending = "cuisine"
            return join(*lines, t["no_match"])
        here = min(options, key=lambda o: o.total)
        if s.limit is None or here.total <= s.limit:
            return self.present(s, {here.rid: here.items}, now, lines, "", None)
        named = bool(s.restaurant or s.cuisines)
        if named:
            others = [o for rid in RESTAURANTS if rid != here.rid and self.available(s, rid, now) and (o := propose(rid, w))]
            if others or s.restaurant:
                lines.append(t["impossible_here"].format(name=RESTAURANTS[here.rid]["name"], budget=money(s.limit), min=money(here.total)))
            if others:
                best = max(others, key=lambda o: o.score)
                return self.present(s, {best.rid: best.items}, now, lines + [t["in_budget"]], "", None)
        everywhere = [o for rid in RESTAURANTS if (self.available(s, rid, now) or not any(self.available(s, r, now) for r in RESTAURANTS))
                      and (o := cheapest(rid, w))] if not named or not s.restaurant else []
        # самса на ужин троим не годится: берём самое дешёвое из полноценных блюд
        solid = [o for o in everywhere if all(i.weight >= 300 for i in o.items)] or everywhere or [here]
        best = min(solid, key=lambda o: o.total)
        people = w.people
        lines.append(t["impossible" if people > 1 else "impossible_one"].format(budget=money(s.limit), people=people))
        s.budget = None                             # гость увидел настоящую цену, дальше считаем от неё
        return self.present(s, {best.rid: best.items}, now, lines + [t["cheapest"]], "", None)

    def advise_dishes(self, s: Session, now: datetime) -> str:
        t, lines = T[s.language], []
        w, bags, extra_variants, near_only = s.wish(), {}, [], True
        chosen: str | None = None
        # Ресторан, где есть больше всего из названного: чтобы не везти из двух мест без нужды
        free = [d for d in s.dishes if not d.restaurant]
        if not s.restaurant and len(free) > 1:
            count = {rid: sum(bool(menu.search(d.name, rid).items) for d in free) for rid in RESTAURANTS}
            top = max(count.values())
            if top > 1:
                chosen = max((rid for rid in count if count[rid] == top), key=lambda rid: self.available(s, rid, now))
        for d in s.dishes:
            rid = d.restaurant or (s.restaurant if len(s.dishes) == 1 or not any(x.restaurant for x in s.dishes) else None)
            items = list(menu.search(d.name, rid or chosen).items)
            if not items and chosen and not rid:
                items = list(menu.search(d.name).items)
            name = nominative(d.name)
            if rid and not items:
                items = list(menu.search(d.name).items)
                lines.append(t["not_here" if items else "nowhere"].format(name=RESTAURANTS[rid]["name"], phrase=name))
                if items:
                    same = sorted((i for i in menu.ITEMS if i.rid == rid and i.role == items[0].role and suits(i, w)
                                   and i.role in ("dessert", "drink", "soup", "salad")), key=lambda i: i.price)
                    if same:                    # торта в NAN нет, но чизкейки есть
                        same.sort(key=lambda i: "чизкейк" not in i.name.lower() if items[0].role == "dessert" else 0)
                        lines.append(t["there"].format(items=", ".join(t["single"].format(name=i.name, price=money(i.price)) for i in same[:3])))
                    lines.append(t["elsewhere"])
                    if not self.available(s, items[0].rid, now):
                        items.sort(key=lambda i: not self.available(s, i.rid, now))
            if not items:
                self.store.event("missing", d.name, now)
                if not rid:
                    lines.append(t["not_anywhere"].format(phrase=name))
                similar = [i for i in menu.search(d.name).near if not i.mismatch and suits(i, w)]
                near = [i for i in similar if self.available(s, i.rid, now)] or similar
                if not near:
                    continue
                item = min(near, key=lambda i: (abs(len(i.name.split()) - 2) > 1, i.price))
                twins = [i for i in near if i.name == item.name and i.price == item.price and i.rid != item.rid]
                lines.append(t["near"].format(items=t["single"].format(name=item.name, price=money(item.price)) + " (" + ", ".join(RESTAURANTS[i.rid]["name"] for i in [item] + twins[:2]) + ")"))
                bags.setdefault(item.rid, Counter())[item] += d.quantity or 1
                continue
            near_only = False
            self.store.event("dish", " ".join(menu.tokens(d.name)), now)
            bag, variants, note = self.pick(s, d, items, now)
            lines += note
            for i, n in bag.items():
                bags.setdefault(i.rid, Counter())[i] += n
            extra_variants += variants
        if not bags:
            s.pending = "cuisine"
            s.dishes = []
            return join(*lines, t["ask_other"])
        limit = s.limit
        if limit and total(bags) > 2 * limit:
            lines.append(t["impossible_dish"].format(budget=money(limit)))
        return self.present(s, bags, now, lines, "" if near_only or s.restaurant else t["why_dish"], None, extra_variants[:3], near=near_only)

    def pick(self, s: Session, d: Dish, items: list[Item], now: datetime) -> tuple[Counter, list[Item], list[str]]:
        """Из подходящих под фразу позиций собирает порции на всех гостей."""
        t, w = T[s.language], s.wish()
        opened = [i for i in items if self.available(s, i.rid, now)]
        note = []
        if not opened:
            slot = self.slot([items[0].rid], s.mode, s.at, now)
            note.append(t["preorder"].format(name=RESTAURANTS[items[0].rid]["name"], slot=self.show(s, slot, now)))
        base = opened or items
        good = [i for i in base if suits(i, w)] or base
        if s.spicy:
            good = [i for i in good if i.hot] or good
        good = [i for i in good if i.serves <= max(w.people, 1)] or good
        exact = [i for i in good if set(menu.tokens(i.name)) == set(menu.tokens(d.name))]
        solid = [i for i in good if not i.mismatch] or good
        first = exact[0] if exact else solid[0]
        same = [i for i in solid if i.rid == first.rid]
        if not exact and s.limit:
            affordable = [i for i in solid if i.price * (d.quantity or (w.people if i.serves == 1 and i.role in ("main", "kids") else 1)) <= s.limit]
            if affordable and first not in affordable:
                first = affordable[0]
                same = [i for i in solid if i.rid == first.rid]
        shared = first.role in ("main", "breakfast", "kids")
        if d.quantity is None and shared and w.people > 1 and len(same) > 1 and not exact and len(s.dishes) == 1:
            offer = propose(first.rid, w, items=same) or cheapest(first.rid, w, same)     # «плов на троих»: разные пловы
            if offer:
                return offer.items, [i for i in same if i not in offer.items and i.serves == 1], note
        if d.quantity is None and not exact and len(same) > 1:
            ranked = sorted(same, key=lambda i: (i.role not in ("main", "drink", "dessert", "soup"), i.serves > 1, i.price))
            first = ranked[min(1, len(ranked) - 1)] if ranked[0].price * 1.6 < ranked[min(1, len(ranked) - 1)].price and first.role == "main" else ranked[0]
        quantity = d.quantity or (max(1, w.people // first.serves) if first.approx else -(-w.people // first.serves) if shared else w.people if first.role == "soup" or (first.role == "drink" and 0 < first.volume < 800) else 1)
        variants = [i for i in same if i is not first and i.serves == 1][:3] if not exact or len(same) > 1 else []
        return Counter({first: quantity}), variants, note

    def present(self, s: Session, bags: Bags, now: datetime, lines: list[str], why: str = "", alt: Offer | None = None,
                variants: list[Item] = (), approx: bool = False, near: bool = False) -> str:
        t = T[s.language]
        s.offer, s.pending = bags, "offer"
        cuisine = "cuisine_kk" if s.language == "kk" else "cuisine"
        note = self.time_note(s, list(bags), now)
        if note:
            lines.append(note)
        people = s.people
        label = t["just"] if not people or near or s.dishes and people == 1 else t["one"] if people == 1 else t["many"].format(n=people)
        for rid, bag in bags.items():
            r = RESTAURANTS[rid]
            lines.append("\n" + t["advise"].format(name=r["name"], cuisine=r[cuisine], address=short(self.branch(s, rid, now)["address"])))
            if why and len(bags) == 1:
                lines.append(why)
            lines.append(t["set"].format(people=label, items=listing(s, {rid: bag}, details=True), total=money(total({rid: bag}))))
        if len(bags) > 1:
            lines.append(t["grand"].format(total=money(total(bags))))
        elif people and people >= 6 and not near:
            lines.append(t["per"].format(price=money(round(total(bags) / people / 10) * 10)))
        if s.limit and s.limit < total(bags) <= 2 * s.limit:
            lines.append(t["over_dish"].format(over=money(total(bags) - s.limit)))
        items = [i for bag in bags.values() for i in bag]
        risky = any(i.mentions(food) for i in items for food in s.allergies)
        variants = [i for i in variants if not any(i.mentions(food) for food in s.allergies)]
        if approx or any(i.approx for i in list(items) + list(variants)):
            lines.append(t["approx"])
        if hot := [i.name for i in items if i.hot]:
            if s.spicy is not True:
                lines.append(t["hot_warn"].format(items=", ".join(hot)))
        elif s.spicy is False and (pepper := [i.name for i in items if "подаётся с острым" in i.hot_note]):
            lines.append(t["pepper"].format(items="», «".join(pepper)))
        if odd := [i.name for i in items if i.mismatch]:
            lines.append(t["mismatch"].format(items="», «".join(odd)))
        for food in [f for f in dict.fromkeys(s.exclude + s.allergies) if any(i.mentions(f) for i in items)]:
            who = "», «".join(i.name for i in items if i.mentions(food))
            lines.append(t["allergy_yes" if food in s.allergies else "comp_yes"].format(name=who, foods=food))
        if hidden := [f for f in s.allergies if not any(i.mentions(f) for i in items)]:
            lines.append(t["allergy"].format(foods=", ".join(hidden)))
        elif s.exclude and not any(i.mentions(f) for f in s.exclude for i in items):
            lines.append(t["exclude"].format(foods=", ".join(s.exclude)))
        if s.light and all(i.light or i.role == "drink" for i in items):
            lines.append(t["light"])
        if variants:
            lines.append(t["variants"].format(items=", ".join(t["single"].format(name=i.name, price=money(i.price)) for i in variants)))
        if alt:
            r = RESTAURANTS[alt.rid]
            lines.append("\n" + t["alt"].format(name=r["name"], cuisine=r[cuisine]))
        lines.append("\n" + t["go_risky" if risky else "near_q" if near else "go"])
        return join(*lines).strip()

    def mild(self, s: Session) -> str:
        t = T[s.language]
        s.pending = "offer"
        lines = [t["mild_ok"]]
        items = [i for bag in s.offer.values() for i in bag]
        if pepper := [i.name for i in items if "подаётся с острым" in i.hot_note]:
            lines.append(t["pepper"].format(items="», «".join(pepper)))
        if hot := [i.name for i in menu.ITEMS if i.rid in s.offer and i.hot and i.role == "main" and not i.composition][:3]:
            lines.append(t["mild_avoid"].format(items=", ".join(hot)))
        return join(*lines, t["go"])

    def another(self, s: Session, action: str, now: datetime) -> str:
        t = T[s.language]
        old = s.offer or s.cart
        price = total(old)
        s.cart, s.upsold, s.extra = {}, False, None
        if action == "cheaper":
            offers = []
            for rid, tag in self.candidates(s):
                w = s.wish(tag)
                w.budget = price - 1
                if self.available(s, rid, now) and (o := propose(rid, w) or cheapest(rid, w)) and o.total < price:
                    offers.append(o)
            if s.dishes:
                for d in s.dishes[:1]:
                    pool = [i for i in menu.search(d.name).items if suits(i, s.wish()) and self.available(s, i.rid, now) and i.serves <= (s.people or 1)]
                    offers = [o for rid in {i.rid for i in pool} if (o := cheapest(rid, s.wish(), [i for i in pool if i.rid == rid])) and o.total < price]
            if not offers:
                s.offer, s.pending = old, "offer"
                return t["no_more"]
            best = min(offers, key=lambda o: o.total) if s.dishes else max(offers, key=lambda o: o.score)
            return self.present(s, {best.rid: best.items}, now, [])
        s.skipped |= {i.id for bag in old.values() for i in bag}
        s.dishes, s.offer = [], {}
        first = next(iter(old), None)
        offers = [o for rid, tag in self.candidates(s) if self.available(s, rid, now) and (o := propose(rid, s.wish(tag), frozenset(s.skipped)))]
        offers.sort(key=lambda o: (o.rid == first, -o.score))
        if not offers:
            s.offer, s.pending = old, "offer"
            return t["no_more"]
        return self.present(s, {offers[0].rid: offers[0].items}, now, [])

    # --- корзина ----------------------------------------------------------
    def accept(self, s: Session) -> None:
        for rid, bag in s.offer.items():
            s.cart.setdefault(rid, Counter()).update(bag)
        s.offer = {}

    def add(self, s: Session, dishes: list[Dish], now: datetime) -> str:
        t, done, lines = T[s.language], [], []
        for d in dishes:
            items: list[Item] = []
            for rid in ([d.restaurant] if d.restaurant else list(s.cart)):
                items += menu.search(d.name, rid).items
            items = items or list(menu.search(d.name).items)
            items = [i for i in items if suits(i, s.wish())] or items
            if not items:
                self.store.event("missing", d.name, now)
                lines.append(t["not_anywhere"].format(phrase=nominative(d.name)))
                continue
            exact = [i for i in items if set(menu.tokens(i.name)) == set(menu.tokens(d.name))]
            item = exact[0] if exact else min(items, key=lambda i: (i.mismatch, i.serves > 1, i.price))
            s.cart.setdefault(item.rid, Counter())[item] += d.quantity or 1
            done.append(t["each" if (d.quantity or 1) > 1 else "single"].format(n=d.quantity, name=item.name, price=money(item.price)))
            if item.hot and s.spicy is not True:
                lines.append(t["hot_warn"].format(items=item.name))
            for food in s.exclude + s.allergies:
                if item.mentions(food):
                    lines.append(t["allergy_yes" if food in s.allergies else "comp_yes"].format(name=item.name, foods=food))
        if done:
            lines.insert(0, t["added"].format(items=", ".join(done)))
            if s.limit and total(s.cart) > s.limit:
                lines.append(t["over_dish"].format(over=money(total(s.cart) - s.limit)))
        return self.next_step(s, now, join(*lines))

    def remove(self, s: Session, p, now: datetime) -> str:
        t = T[s.language]
        bags = s.cart or s.offer
        first, rest = p.dishes[0], p.dishes[1:]
        match = [(rid, i) for rid, bag in bags.items() for i in bag if i in menu.search(first.name, rid).items]
        if not match and p.action == "replace" and rest:        # «вместо X дай Y» и «замени X на Y»
            first, rest = p.dishes[1], [p.dishes[0]]
            match = [(rid, i) for rid, bag in bags.items() for i in bag if i in menu.search(first.name, rid).items]
        if not match:
            return join(t["not_in_cart"], t["left"].format(items=listing(s, bags), total=money(total(bags))))
        for rid, i in match:
            if first.quantity and first.quantity < bags[rid][i]:
                bags[rid][i] -= first.quantity
            else:
                del bags[rid][i]
            if not bags[rid]:
                del bags[rid]
        text = t["removed"].format(items=", ".join(i.name for _, i in match))
        if p.action == "replace" and rest:
            if s.offer:
                self.accept(s)
            return join(text, self.add(s, rest, now))
        if not bags:
            s.pending, s.offer, s.cart, s.upsold = "cuisine", {}, {}, False
            return join(text, t["empty"])
        if s.cart:
            return self.next_step(s, now, text)
        return join(text, t["left"].format(items=listing(s, bags), total=money(total(bags))), t["go"])

    # --- оформление -------------------------------------------------------
    def delivery_note(self, s: Session) -> str:
        t = T[s.language]
        if s.mode != "delivery" or not s.zone:
            return ""
        lines = []
        for rid, bag in s.cart.items():
            q = rules.delivery_quote(total({rid: bag}), s.zone)
            many, name = len(s.cart) > 1, RESTAURANTS[rid]["name"]
            key = ("free" if q.free else "fee") + ("_multi" if many else "")
            lines.append(t[key].format(name=name, threshold=money(q.threshold), missing=money(q.missing), fee=q.fee_from))
        return join(*lines)

    def news(self, s: Session) -> str:
        note = self.delivery_note(s)
        if note == s.last_delivery:
            return ""
        s.last_delivery = note
        return note

    def next_step(self, s: Session, now: datetime, before: str = "") -> str:
        t = T[s.language]
        late = self.time_note(s, list(s.cart), now)
        before = join(before, late)

        def ask(what: str, text: str) -> str:
            s.pending = what
            return join(before, text)
        if not s.mode:
            return ask("mode", join(t["left"].format(items=listing(s, s.cart), total=money(total(s.cart))), t["mode"]))
        if s.mode == "delivery" and not s.zone:
            return ask("zone", t["zone"])
        if not s.upsold:
            s.upsold = True
            rid = next(iter(s.cart))
            missing = rules.delivery_quote(total({rid: s.cart[rid]}), s.zone).missing if s.mode == "delivery" else 0
            room = s.limit - total(s.cart) if s.limit else None
            item = upsell(rid, s.cart[rid], s.wish(), room, missing)
            if item:
                s.extra = item
                after = total(s.cart) + item.price
                over = max(0, after - s.limit) if s.limit else 0
                free = 0 < missing <= item.price
                key = "up_over_free" if over and free else "up_over" if over else "up_free" if free else "up_total"
                return ask("upsell", join(self.news(s), t["upsell"].format(name=item.name, price=money(item.price)), t[key].format(total=money(after), over=money(over))))
        if s.mode == "delivery" and not s.address:
            return ask("address", join(self.news(s), t["address"]))
        if not s.at and not s.asap:
            return ask("time", t["time"].format(slot=self.show(s, self.slot(list(s.cart), s.mode, None, now), now)))
        if not s.payment:
            return ask("payment", t["payment"])
        return ask("confirm", self.summary(s, now))

    def note(self, s: Session) -> str:
        t = T[s.language]
        parts = [t["allergic"].format(foods=", ".join(s.allergies))] if s.allergies else []
        parts += [t["without"].format(foods=", ".join(s.exclude))] if s.exclude else []
        parts += [t["nospicy"]] if s.spicy is False else []
        parts += [t["s_light"]] if s.light else []
        return "; ".join(parts)

    def moment(self, s: Session, now: datetime) -> datetime:
        return self.slot(list(s.cart), s.mode, s.at, now)

    def summary(self, s: Session, now: datetime) -> str:
        t = T[s.language]
        lines = [t["summary"]]
        lines += [f"{RESTAURANTS[rid]['name']}:\n{listing(s, {rid: bag})}" for rid, bag in s.cart.items()]
        paid = s.mode == "delivery" and any(not rules.delivery_quote(total({rid: bag}), s.zone).free for rid, bag in s.cart.items())
        lines.append(t["s_total"].format(total=money(total(s.cart))) + (t["s_courier"] if paid else "") + "\n")
        if s.mode == "delivery":
            lines += [t["s_delivery"].format(address=s.address, zone=t[s.zone]), self.delivery_note(s)]
        else:
            lines.append(t["s_pickup"].format(address="; ".join(f"{RESTAURANTS[rid]['name']}, {self.branch(s, rid, now)['address']}" for rid in s.cart)))
        lines += [t["s_time"].format(slot=self.show(s, self.moment(s, now), now)), t["s_pay"].format(pay=t[s.payment])]
        if note := self.note(s):
            lines.append(t["s_note"].format(note=note))
        return join(*lines, "\n" + t["confirm"])

    def submit(self, s: Session, now: datetime) -> str:
        t = T[s.language]
        slot = self.moment(s, now)
        if s.at and slot != s.at:
            s.at = slot
            return t["moved"].format(slot=self.show(s, slot, now))
        order_id = self.store.add_order(s.guest, {
            "items": [{"id": i.id, "restaurant": RESTAURANTS[rid]["name"], "name": i.name, "price": i.price, "quantity": n} for rid, bag in s.cart.items() for i, n in bag.items()],
            "total": total(s.cart), "mode": s.mode, "zone": s.zone if s.mode == "delivery" else None, "address": s.address if s.mode == "delivery" else None,
            "pickup": [self.branch(s, rid, now)["address"] for rid in s.cart] if s.mode == "pickup" else None,
            "delivery": self.delivery_note_ru(s), "time": slot.isoformat(" ", "minutes"), "payment": T["ru"][s.payment], "note": self.note(s), "people": s.people}, now)
        text = t["done"].format(id=order_id, slot=self.show(s, slot, now))
        s.__init__(guest=s.guest, language=s.language, lock=s.lock)
        return text

    def delivery_note_ru(self, s: Session) -> str:
        language, s.language = s.language, "ru"
        try:
            return self.delivery_note(s)
        finally:
            s.language = language

    def reopen(self, s: Session, text: str, now: datetime) -> str:
        """«Что поправить?»: стираем названное поле и спрашиваем заново."""
        t = parse.fold(text)
        for pattern, names in FIELDS:
            if re.search(pattern, t):
                for name in names:
                    setattr(s, name, None)
                s.asap = s.asap and "at" not in names
                return self.next_step(s, now)
        if re.search(r"блюд|заказ|еду|тагам", t):
            return self.another(s, "another", now)
        return self.next_step(s, now)

    def info(self, s: Session, rid: str | None, text: str, now: datetime) -> str:
        """Вопросы об условиях доставки, адресах и часах работы."""
        t = T[s.language]
        if re.search(r"(?:сколько|какая|какие|цена|услови|платн|бесплатн|канша|тегин).{0,20}(?:доставк|жеткиз)|доставк\w* .{0,12}(?:сколько|стоит|платн|бесплатн)|жеткиз\w* .{0,12}(?:канша|тегин)", text):
            return t["i_delivery"]
        if not re.search(r"до скольки|до какого часа|во сколько (?:вы )?(?:откр|закр)|режим работы|часы работы|график|(?:вы|сейчас|еще) (?:открыт|работает)|работаете|где (?:вы |он |это )?наход|как(?:ой|ие) (?:у вас )?адрес|кашан(?:га)? (?:дейин|ашыл|жабыл)|кай жерде|жумыс уакыт", text):
            return ""
        rid = rid or next(iter(s.cart or s.offer), None)
        lines = []
        for r in [RESTAURANTS[rid]] if rid else RESTAURANTS.values():
            for b in r["branches"]:
                state = t["i_open" if rules.is_open(b, now) else "i_closed"]
                lines.append(t["i_place"].format(name=r["name"], address=b["address"], open=b["open"], close=b["close"])[:-1] + f" ({state}).")
        return "\n".join(lines)

    # --- вопросы ----------------------------------------------------------
    def composition(self, s: Session, dishes: list[Dish], text: str, now: datetime) -> str:
        t = T[s.language]
        bags = s.cart or s.offer
        food = asked_food(text)
        if food:                                    # «есть ли в чизкейке молоко?»: блюдо ищем без самого продукта
            words = " ".join(w for w in parse.fold(text).split() if menu.food_group(w) != food)
            dishes = [Dish(name=name) for name, _, _ in menu.find_dishes(words)]
        mine = {i for bag in bags.values() for i in bag}
        items = [next((i for i in f.items if i in mine), f.items[0]) for d in dishes if (f := menu.search(d.name, next(iter(bags), None))).items or (f := menu.search(d.name)).items]
        items = items or [i for bag in bags.values() for i in bag if i.role not in ("drink", "bread")][:3]
        if not items:
            return "" if food else t["comp_which"]
        if food:
            yes = [i.name for i in items if i.mentions(food)]
            no = [i.name for i in items if not i.mentions(food)]
            lines = [t["comp_yes"].format(name="», «".join(yes), foods=food)] if yes else []
            if no:
                self.store.add_question(s.guest, f"Состав: есть ли {food} в «{', '.join(no)}»? Гость: {text}", now)
                lines += [t["comp_unknown"].format(name="», «".join(no), foods=food), t["handoff"]]
            return join(*lines)
        lines = [t["comp"].format(name=i.name, restaurant=RESTAURANTS[i.rid]["name"], price=money(i.price), text=i.composition or i.description or t["comp_none"]) for i in items[:2]]
        lines += [t["mismatch"].format(items=i.name) for i in items[:2] if i.mismatch]
        return join(*lines, t["comp_note"])

    def show_menu(self, s: Session, p) -> str:
        t = T[s.language]
        rid = p.restaurant or s.restaurant or next(iter(s.cart or s.offer), None)
        cuisine = "cuisine_kk" if s.language == "kk" else "cuisine"
        if not rid and not p.course and not p.cuisines and not p.kids:
            s.pending = "cuisine"
            return t["menu_all"].format(items="; ".join(f"{r['name']} ({r[cuisine]})" for r in RESTAURANTS.values()))
        rids = [rid] if rid else [r for r, _ in self.candidates(s)][:3]
        lines = []
        for r in rids:
            role = "kids" if p.kids else p.course or s.course
            items = sorted((i for i in menu.ITEMS if i.rid == r and i.role == role and suits(i, s.wish())), key=lambda i: i.price)
            if not items:
                continue
            step = max(1, len(items) // 6)
            some = items[::step][:6]                 # от дешёвых к дорогим, а не только дешёвые
            more = t["menu_more"].format(n=len(items) - len(some)) if len(items) > len(some) else ""
            lines.append(t["menu"].format(name=RESTAURANTS[r]["name"], items=", ".join(t["single"].format(name=i.name, price=money(i.price)) for i in some), more=more))
        if not lines:
            return t["no_match"]
        s.pending = "cuisine" if not (s.cart or s.offer) else s.pending
        return join(*lines, t["menu_q"])


FIELDS = ((r"адрес|мекенжай", ["address", "zone"]), (r"врем|уакыт", ["at"]), (r"оплат|толем", ["payment"]), (r"самовывоз|доставк|жеткиз", ["mode"]))


def label(key: str) -> str:
    """Телефон гостя не храним: оператору достаточно канала и последних знаков."""
    return ("WhatsApp …" if key.startswith("wa:") else "Веб-чат …") + key[-4:]


def nominative(phrase: str) -> str:
    """«пиццу с ананасами» -> «пицца с ананасами»"""
    first, _, rest = phrase.partition(" ")
    if len(first) > 3 and first[-1] in "ую" and first not in ("тофу", "рагу"):
        first = first[:-1] + ("а" if first[-1] == "у" else "я")
    return f"{first} {rest}".strip()


def join(*parts: str) -> str:
    """Каждая мысль с новой строки: так удобнее читать в WhatsApp."""
    return "\n".join(x for x in parts if x).replace("»»", "»")


def parse_at(text: str, now: datetime) -> datetime | None:
    moment = parse.when(text, now)
    return moment.at if moment else None


def menu_free(gemini: Gemini, text: str, now: datetime):
    """Ответ на вопрос об адресе разбираем только кодом: адрес не уходит в модель, а улица не станет блюдом."""
    from .nlu import from_code
    p = from_code(text, now).params
    p.intent, p.dishes, p.cuisines, p.course, p.restaurant, p.people, p.action, p.kids, p.exclude = "order", [], [], None, None, None, None, False, []
    return p


def asked_food(text: str) -> str | None:
    """«есть ли в плове орехи?» -> «орехи»"""
    t = parse.fold(text)
    if not re.search(r"есть ли|бар ма|содерж|состав|кладете|добавляете", t):
        return None
    for pattern, name in menu._FOOD_ASK:
        if pattern.search(t) and (name not in ("мясо", "рыба", "морепродукты", "курица", "говядина", "баранина", "конина") or re.search(r"\bв\b|содерж|состав", t)):
            return name
    return None
