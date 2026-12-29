"""Подбор набора под людей и бюджет. Чистый код: перебор сочетаний, модель сюда не вмешивается."""
from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations
from statistics import median
import re

from .menu import CUISINES, ITEMS, Item

COURSES = {"main": {"main"}, "breakfast": {"breakfast"}, "soup": {"soup"}, "salad": {"salad"}, "dessert": {"dessert"},
           "drink": {"drink"}, "snack": {"snack"}, "side": {"side"}}


SIGNATURE = {"uzbek": r"плов|лагман|мант", "kazakh": r"бешбармак|куырдак", "asian": r"сомян|рамен|рис|фунчоз|лагман|ролл|филадельф",
             "turkish": r"донер|дурум|кебаб|чопшиш|изгара|пиде", "fastfood": r"бургер|донер|дурум"}


@dataclass
class Wish:
    people: int = 1
    budget: int | None = None                  # на всех
    spicy: bool | None = None
    kids: bool = False
    exclude: list[str] = field(default_factory=list)
    course: str = "main"
    tag: str | None = None
    light: bool = False                        # просили полегче: ПП, диета


@dataclass
class Offer:
    rid: str
    items: Counter                             # Item -> количество
    score: float = 0.0

    @property
    def total(self) -> int:
        return sum(i.price * n for i, n in self.items.items())

    @property
    def approx(self) -> bool:
        return any(i.approx for i in self.items)


def suits(item: Item, w: Wish) -> bool:
    """Подходит ли позиция под ограничения гостя."""
    if w.spicy is not True and item.hot:
        return False                           # острое сами предлагаем, только если попросили
    if any(item.mentions(food) for food in w.exclude):
        return False
    if w.light and not item.light and item.role in ("main", "soup", "salad", "side", "snack", "dessert", "kids") and w.course not in ("dessert", "breakfast", "snack"):
        return False
    if w.exclude and not (item.description or item.composition):
        return False                           # состав неизвестен совсем: не рискуем
    return True


def pool(rid: str, w: Wish) -> list[Item]:
    roles = COURSES[w.course]
    if w.kids and w.course == "main":
        roles = {"kids"}
    if w.light and w.course == "main":
        roles = {"main", "soup", "salad"}      # полегче это часто суп или салат
    limit = next((pattern for r, pattern in CUISINES.get(w.tag or "", []) if r == rid), None)
    out = []
    for i in ITEMS:
        if i.rid != rid or i.role not in roles or i.mismatch or not suits(i, w):
            continue
        if limit and not re.search(limit, f"{i.category} {i.name.lower()}"):
            continue
        if w.course == "main" and "завтрак" in i.name.lower():
            continue
        if w.tag == "coffee" and "кофе" not in i.in_name:
            continue
        if w.course == "main" and not w.kids and i.serves == 1 and 0 < i.weight < 200:
            continue                           # 180 г это не ужин
        if w.course == "drink" and w.people <= 2 and i.volume >= 800:
            continue
        out.append(i)
    return out


def cheapest(rid: str, w: Wish, items: list[Item] | None = None) -> Offer | None:
    """Самый недорогой способ накормить всех в этом ресторане."""
    items = [i for i in (pool(rid, w) if items is None else items) if i.serves <= w.people]
    if not items:
        return None
    singles = [i for i in items if i.serves == 1]
    best = Offer(rid, Counter({min(singles, key=lambda i: i.price): w.people})) if singles else None
    for big in (i for i in items if i.serves > 1):
        count, rest = divmod(w.people, big.serves)
        if rest and not singles:
            count, rest = count + 1, 0
        o = Offer(rid, Counter({big: count}))
        if rest:
            o.items[min(singles, key=lambda i: i.price)] += rest
        if best is None or o.total < best.total:
            best = o
    return best


def _spread(items: tuple[Item, ...], people: int) -> Counter:
    each, extra = divmod(people, len(items))
    ordered = sorted(items, key=lambda i: i.price)
    return Counter({i: each + (k < extra) for k, i in enumerate(ordered)})


def propose(rid: str, w: Wish, skip: frozenset = frozenset(), items: list[Item] | None = None) -> Offer | None:
    """Лучший набор: всем хватает, бюджет не превышен, блюда разные."""
    base = pool(rid, w) if items is None else items
    base = [i for i in base if i.id not in skip and i.serves <= w.people]
    singles = [i for i in base if i.serves == 1]
    if not base:
        return None
    share = 0.8 if w.people <= 2 else 0.72                      # остальное: салаты, напитки, допродажа
    typical = median(i.price for i in singles) if singles else 4000
    if w.course == "main":
        typical = min(typical, 5000)
    target = w.budget * share if w.budget else typical * w.people
    # без нужды не тратим весь большой бюджет: 40 000 ₸ на двоих не повод продать 40 000 ₸
    target = min(target, typical * 1.7 * w.people)
    cap = w.budget or float("inf")
    near = sorted(singles, key=lambda i: abs(i.price * w.people - target))[:9]
    cheap = sorted(singles, key=lambda i: i.price)[:3]
    choice = list(dict.fromkeys(near + cheap))
    best: Offer | None = None
    sign = SIGNATURE.get(w.tag or "") if w.course == "main" else None
    platters: list[tuple[Item | None, int]] = [(None, 0)]
    for big in (i for i in base if i.serves > 1):
        platters += [(big, q) for q in range(1, min(w.people // big.serves, 3) + 1)]
    for big, q in platters:
        rest = w.people - (big.serves * q if big else 0)
        start = Counter({big: q}) if big else Counter()
        sizes = range(1, min(rest, 4 if w.people >= 8 and not big else 3, len(choice)) + 1) if rest else [0]
        for size in sizes:
            for combo in combinations(choice, size):
                bag = start + (_spread(combo, rest) if size else Counter())
                total = sum(i.price * n for i, n in bag.items())
                if total > cap:
                    continue
                proteins = len({i.protein for i in bag if i.protein})
                score = 1 - abs(total - target) / target + 0.12 * proteins + 0.08 * len({i.category for i in bag}) + 0.05 * len(bag) - (0.15 if any(i.approx for i in bag) else 0)
                if sign and size:
                    score += 0.45 * sum(n for i, n in bag.items() if re.search(sign, i.name.lower())) / sum(bag.values())
                if w.spicy:
                    score += 0.4 * any(i.hot for i in bag)
                if best is None or score > best.score:
                    best = Offer(rid, bag, score)
    if best and w.course == "main" and w.people >= 3:
        _add_extras(best, w, cap)
    return best


def _add_extras(o: Offer, w: Wish, cap: float) -> None:
    """Компании добавляем общий салат и напитки, если остаётся бюджет."""
    want = [("salad", -(-w.people // 4))]
    if w.people >= 6 and not w.light:
        want.append(("drink", w.people))
    for role, need in want:
        options = [i for i in ITEMS if i.rid == o.rid and i.role == role and suits(i, w) and not i.mismatch]
        if role == "drink":                                     # литр на четверых или по стакану каждому
            options = [i for i in options if i.volume >= 200 and not re.search(r"вода|боржоми|бонаква|кофе|латте|капучино", i.name.lower())]
        plans = [(i, need if role == "salad" or i.volume < 800 else -(-need // 4)) for i in options]
        plans = [(i, n) for i, n in plans if o.total + i.price * n <= (cap if cap != float("inf") else o.total * 1.35)]
        if plans:
            item, count = min(plans, key=lambda p: (p[0].price * p[1], p[0].id))
            o.items[item] += count


# --- допродажа ----------------------------------------------------------
# Что подходит к заказу: первое найденное в меню ресторана и берём
_PAIRS = [
    (r"плов|лагман|мант|самс|узбек|шашлык|кебаб|бешбармак|куырдак|шурп|кеспе|казан|мангал", ["чай", "айран", "компот", "морс"]),
    (r"донер|дурум|пиде|чопшиш|кофте|кефте|искандер", ["айран", "кола", "морс"]),
    (r"бургер|пицц|наггетс|стрипс|шницель|чикен|сэндвич", ["кола", "фьюз", "лимонад", "фри"]),
    (r"рамен|вок|ролл|сомян|фунчоз|удон|рис|онигири|филадельф|токпокки|том", ["фьюз", "чай", "кола", "сок"]),
    (r"латте|капучино|американо|раф|чай|кофе|завтрак|омлет|каш", ["круассан", "сырник", "чизкейк", "торт", "пахлав"]),
    (r"торт|чизкейк|пахлав|круассан|сырник|десерт|вафл|панкейк", ["латт", "чай", "лимонад", "компот", "сок"]),
]


def upsell(rid: str, cart: Counter, w: Wish, room: int | None, missing: int) -> Item | None:
    """Одна позиция из того же ресторана. room: сколько осталось до бюджета, missing: до бесплатной доставки."""
    in_cart = {i.role for i in cart}
    options = [i for i in ITEMS if i.rid == rid and i.role in {"drink", "side", "salad", "dessert", "snack"} and i not in cart
               and not i.mismatch and suits(i, w) and i.price <= 4500 and not re.search(r"вода|бонаква|bonaqua|bon aqua|боржоми|ред булл", i.name.lower())]
    if not options:                                             # у Friday только основные блюда
        options = [i for i in ITEMS if i.rid == rid and i.role == "main" and i not in cart and suits(i, w) and i.serves == 1]
        return min(options, key=lambda i: i.price, default=None)
    words: list[str] = []
    names = " ".join(i.name.lower() for i in cart)
    for pattern, pair in _PAIRS:
        if re.search(pattern, names):
            words += [p for p in pair if p not in words]
    words += [p for p in ("чай", "компот", "кола", "лимонад", "сок") if p not in words]
    has_drink = "drink" in in_cart or any(re.search(r"кола|компот|айс ти|морс|чай", i.composition.lower()) for i in cart)

    def rank(i: Item) -> tuple:
        fits = room is None or i.price <= room
        # Добивает до бесплатной доставки. До 500 ₸ сверх бюджета допустимо: гостю об этом скажем и спросим согласие
        closes = 0 < missing <= i.price and missing <= 3000 and (fits or 0 <= room and i.price - room <= 500)
        pair = next((k for k, p in enumerate(words) if p in i.name.lower() or p in i.in_name), 50)
        repeat = i.role in in_cart or (i.role == "drink" and has_drink)
        big = i.role == "drink" and i.volume >= 800 and w.people < 3
        return (repeat, not closes, not fits, pair, big, i.price)
    item = min(options, key=rank)
    return item if room is None or item.price - room <= (500 if item.price > room and 0 < missing <= item.price else 0) else None
