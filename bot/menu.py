"""База меню: загрузка, исправленные теги и поиск. Единственный источник блюд и цен в боте.

Проверить теги глазами: python -m bot.menu > tags.csv
"""
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .parse import _KZ, _RU, fold

DATA = json.loads((Path(__file__).parent.parent / "data/menu.json").read_text("utf-8-sig"))

RID = {"Taksim Fast Food": "taksim", "Wok Point": "wokpoint", "Friday": "friday", "NAN Cakes&Bakes": "nan", "AFSONA": "afsona",
       "Afsona Family": "afsona_family", "Sarqyt": "sarqyt", "Traveler's Coffee": "travelers"}
CUISINE_KK = {"taksim": "түрік фастфуды", "wokpoint": "паназиялық ас", "friday": "халал фастфуд", "nan": "кафе-наубайхана, түрік және еуропа асы",
              "afsona": "шығыс асханасы", "afsona_family": "отбасылық мейрамхана, шығыс және азия асы", "sarqyt": "қазақтың ұлттық асы",
              "travelers": "еуропалық асы бар кофехана"}
RESTAURANTS = {RID[r["name"]]: {
    "id": RID[r["name"]], "name": r["name"], "cuisine": r["cuisine"], "cuisine_kk": CUISINE_KK[RID[r["name"]]],
    "branches": [{"address": b["address"], "open": b["opens"], "close": b["closes"]} for b in r["branches"]]} for r in DATA["restaurants"]}

# Кухня -> рестораны по порядку. Второй элемент ограничивает блюда, если кухня для ресторана не основная.
CUISINES = {
    "asian": [("wokpoint", None), ("afsona_family", r"японск|лагман|рамен|том ям"), ("nan", r"^азия|рамен|удон")],
    "turkish": [("taksim", None), ("sarqyt", r"турецк"), ("nan", r"кефте|кофте|искандер|дурум|люля|митбол")],
    "fastfood": [("taksim", None), ("friday", None), ("wokpoint", r"бургер|пицц|чикен")],
    "uzbek": [("afsona", None), ("afsona_family", r"плов|лагман|мант|самс|узбек|чучвара|мангал|гульханум")],
    "kazakh": [("sarqyt", r"^(?!турецк)"), ("afsona", r"бешбармак|куырдак|кеспе|баурсак"), ("afsona_family", r"бешбармак|куырдак|кеспе")],
    "european": [("travelers", None), ("nan", r"паст|пицц|стейк|шницель|фрикасе|лазань|равиол|фетучини|сем[гё]")],
    "family": [("afsona_family", None), ("nan", None), ("afsona", None)],
    "bakery": [("nan", None), ("travelers", None), ("afsona", None)],
    "breakfast": [("nan", None), ("travelers", None), ("afsona_family", None)],
    "coffee": [("travelers", None)],
}

_ROLE = [("соус", "sauce"), ("комбо", "main"), ("на компанию", "main"), ("завтрак", "breakfast"), ("брекфест", "breakfast"), ("детск", "kids"),
         ("суп", "soup"), ("салат", "salad"), ("гарнир", "side"), ("напитки", "drink"), ("лимонад", "drink"), ("авторский чай", "drink"),
         ("десерт", "dessert"), ("пахлава", "dessert"), ("сладости", "dessert"), ("снеки", "dessert"), ("хлеб", "bread"),
         ("закуски", "snack"), ("выпечка", "snack")]
# Правки к категориям сайта: номер позиции -> настоящая роль
_ROLE_FIX = {rid: role for role, ids in {
    "bread": (41, 99, 241, 334, 338, 486, 605, 608, 610), "snack": (40, 83, 84, 88, 640, 641, 642, 643), "dessert": (238, 239, 644),
    "main": (159, 160, 420, 421, 422, 423, 424, 425, 426, 637, 645, 646, 647, 648, 649, 650, 651, 654, 655, 656, 671, 672, 673, 674),
    "drink": (627, 628, 629, 630, 631, 632, 633, 634, 635), "salad": (636, 657), "breakfast": (638, 639, 652, 653)}.items() for rid in ids}
# На сколько человек: сказано в названии, описании или видно по числу порций в наборе
_SERVES = {3: 2, 4: 2, 5: 2, 15: 3, 54: 2, 55: 2, 56: 2, 260: 2, 326: 6, 327: 4, 328: 5, 404: 2, 405: 4, 457: 2, 514: 2, 515: 2, 516: 2, 517: 3,
           588: 2, 761: 2, 762: 2, 763: 2}
# Здесь порция не указана, оценка по весу (около 350 г на человека). Бот говорит «примерно».
_SERVES_BY_WEIGHT = {325: 4, 329: 7, 330: 3, 331: 2, 484: 2, 572: 4}
# Описание на сайте не про это блюдо: сами такие позиции не советуем, а при заказе предупреждаем
MISMATCH = {9, 113, 192, 194, 430}

_CANON = [(re.compile(p), c) for p, c in [
    (r"^(?:куриц|курин|курят|курочк|цыпл|чикен$|chicken$|тауык|товук|тавук)", "курица"), (r"^(?:говя|телят|биф$|сиыр)", "говядина"),
    (r"^(?:баран|ягн|кой$)", "баранина"), (r"^(?:лосос|сем[г]|salmon)", "лосось"), (r"^(?:конин|жылкы)", "конина"),
    (r"^(?:палау|пылау|plov|плов)", "плов"), (r"^(?:чай$|чая$|чаю$|чае[кмв]|шай$)", "чай"), (r"^бе[шс]п?бармак", "бешбармак"), (r"^(?:пиц|pizza)", "пицца"),
    (r"^(?:кока|кол[аоуы]$|колой|coca|cola)", "кола"), (r"^(?:картош|картоф)", "картофель"), (r"^(?:шурп|шорп|сорп)", "шурпа"),
    (r"^(?:ролл|roll)", "ролл"), (r"^(?:суши|сушы|sushi)", "суши"), (r"^(?:лепеш|лепёш)", "лепешка"), (r"^ба[уы]+рсак", "баурсак"), (r"^(?:кофе|coffee)", "кофе"), (r"^(?:су|воды|воду|водой|вода|water)$", "вода"),
    (r"^(?:десерт|сладк|сладост|татти)", "десерт"), (r"^(?:напит|сусын)", "напиток"), (r"^(?:суп|сорпа)", "суп"), (r"^(?:донер|doner)", "донер"),
    (r"^(?:дурум|durum)", "дурум"), (r"^(?:кебаб|кебап|кауап|kebab)", "кебаб"), (r"^шашлы", "шашлык"), (r"^самс", "самса"), (r"^мант(?:ы|и|а|у|ов|ами|ам)?$", "манты"),
    (r"^(?:cheese|чиз)burger|^чизбургер", "чизбургер"), (r"^chickenburger|^чикенбургер", "чикенбургер"), (r"^(?:цезар)", "цезарь"), (r"^маргарит", "маргарита"),
    (r"^пе+п+ерон", "пепперони"), (r"^мяс", "мясо"), (r"^(?:рыб|балык)", "рыба"), (r"^креветк", "креветки")]]
_ENDING = re.compile(r"(?<=\w{3})(?:ами|ями|ого|его|ому|ему|ыми|ими|ая|яя|ое|ее|ые|ие|ый|ий|ой|ей|ом|ем|ам|ям|ах|ях|ую|юю|ов|ев|[уюаяоеыиь])$")
_WORD = re.compile(r"[a-zа-я]+|\d+")
PROTEINS = {"курица", "говядина", "баранина", "лосось", "конина", "рыба", "мясо", "креветки"}
_SKIP = set("""с со из в во на по и или а для к от без за до у о об не ни же бы ли это то что как так мне нам нас мы я вы ты он она они меня вас есть
один одна одно два две три пара штук шт порц порция гр мл литр л""".split())


@lru_cache(maxsize=20_000)
def canon(word: str) -> str:
    for pattern, name in _CANON:
        if pattern.search(word):
            return name
    return _ENDING.sub("", word)


def tokens(text: str) -> list[str]:
    out = []
    for word in _WORD.findall(fold(text)):
        if word in _SKIP or word.isdigit():
            continue
        c = canon(word)
        out.append(c)
        if re.search(r"бургер|burger", word) and c != "бургер":
            out.append("бургер")
    return out


# --- ингредиенты --------------------------------------------------------
FOODS = {
    "орехи": r"орех|орешк|миндал|фисташ|арахис|кешью|фундук|пахлав|песто|мухаммар|нутелл|nutella|дубайск|гранол",
    "сыр": r"пицц|дорблю|сыр|моцарел|пармезан|чедд|брынз|гауд|сулугуни|страчател|\bфет[аеу]\b|маргарит",
    "молочное": r"пицц|дорблю|молок|молочн|слив(?:к|оч)|сыр|йогурт|моцарел|пармезан|чедд|сметан|творо|крем|брынз|айран|кумыс|кымыз|шубат|курт|маскарпоне|латте|капучино|раф\b|фет[аеу]\b|гауд|сулугуни|страчател|милкшейк|морожен|альфредо|карбонар|бешамел|катык|сузбе",
    "лук": r"\bлук|\bлуч|луков",
    "яйца": r"яйц|яичн|омлет|глазунь|скр[эе]мбл|менемен|майонез",
    "рыба": r"рыб|лосос|семг|судак|осетр|сазан|тунец|филадельф|том.?ям|балык|дария|уха\b|онигири с лосос",
    "морепродукты": r"кревет|краб|морепрод|устри|том.?ям",
    "мясо": r"мяс|говя|телят|баран|ягн|кон(?:ин|ск)|кур(?:иц|ин|оч)|цыпл|чикен|chicken|колбас|сосис|сервелат|салями|ветчин|ростбиф|бекон|пепп?ерон|утин|казы|жая|шужук|суджук|донер|шашлык|кебаб|люля|кофт|кефт|митбол|котлет|фарш|стрипс|наггетс|шницель|манты|пельмен|чучвар|тушпар|куырдак|бешбармак|плов|шурп|шорп|сорпа|бульон|язык|печен|курдю|субпродукт|требух|верблю|перепел|бифштекс|бефстроган|лагман|долма|карта|якитори|буж|карын|нарын|болоньезе",
    "грибы": r"гриб|шампиньон|трюфел",
    "глютен": r"тест[оаеу]|булоч|бриош|лапш|хлеб|лепеш|лаваш|паст[аыу]\b|спагетти|фетучини|пицц|пиде|бургер|круассан|вафл|панкейк|блин|дурум|самс|мант|чебурек|панировк|торт|бисквит|пирож|чизкейк|рамен|удон|баурсак|сухар|гренк",
    "кунжут": r"кунжут|симит", "чеснок": r"чеснок|чесноч", "кинза": r"кинз", "помидоры": r"помидор|томат|черри", "баклажан": r"баклажан",
    "мед": r"\bмед(?:а|ом|ов|у)?\b|медовик",
    "конина": r"кон(?:ин|ск)|казы|жая|шужук", "говядина": r"говя|телят|ростбиф", "баранина": r"баран|ягн|курдю",
    "курица": r"кур(?:иц|ин|оч)|цыпл|чикен|chicken|наггетс|стрипс",
    "морковь": r"морков|\bплов|пилав", "рис": r"\bрис(?:а|ом|овый|овая|овой|овую)?\b|\bплов|пилав|ролл|онигири|суши", "картофель": r"картоф|картош|\bфри\b|\bпюре",
    "соя": r"\bсо(?:я|и|ю|ев\w*)\b|тофу|терияки|рамен|\bвок|\bwok", "цитрусовые": r"лимон|апельсин|лайм|мандарин|грейпфрут|цитрус", "клубника": r"клубни|ягод", "шоколад": r"шокол|какао|нутелл|nutella|брауни",
}
# Назван ли в предложении хоть один продукт: так отличаем состав от рекламной фразы
INGREDIENT = re.compile("|".join(v for k, v in FOODS.items() if k != "глютен") + r"|лепеш|тест[оа]\b|мяс|фарш|соус|овощ|томат|помидор|черри|огур|перец|перц|лук|зелен|гриб|шампин|капуст|салат|баклаж|тыкв|свекл|авокадо"
                        r"|маш\b|бульон|лапш|ветчин|сосис|яблок|груш|карамел|ванил|крем|бисквит|специ|хлеб|булоч|закваск")
# Что похоже на еду полегче: только по описанию из базы, это не расчёт калорий
_LIGHT = re.compile(r"грил|мангал|углях|на огне|запеч|отварн|филе|стейк|салат|суп|бульон|уха\b")
_HEAVY = re.compile(r"\bфри\b|фритюр|жар(?:ен|к)|обжар|панир|кляр|хруст|майонез|цезар|бургер|пицц|пиде|чебурек|самс|наггетс|стрипс|колбас|сосис|бекон|копчен|нутелл|карамел|шокол|крем|слив"
                    r"|дурум|донер|лаваш|тест|чиз|паст|спагетти|фетучини|вафл|булоч|лепеш|гренк|крутон|лапш|рамен|лагман|кеспе|угра|пельмен|чучвар|тушпар|манты|ролл|кола|жирн|курдю|баран|ягн|конин|кокос|острым|сметан|\bмед(?:ом|а)?\b|свит|sweet|сухар|казы")
_FOOD_ASK = [(re.compile(p), name) for name, p in {
    "орехи": r"орех|арахис|миндал|фисташ|жангак", "сыр": r"\bсыр", "молочное": r"молоч|молок|лактоз|\bсут\b", "лук": r"\bлук|пияз", "яйца": r"яйц|яиц|жумыртка",
    "рыба": r"рыб|балык", "морепродукты": r"морепрод|кревет|краб", "мясо": r"мяс|\bет(?:сиз)?\b|вегетар|веган", "грибы": r"гриб", "глютен": r"глютен|пшениц|целиак",
    "кунжут": r"кунжут", "чеснок": r"чеснок|сарымсак", "кинза": r"кинз", "помидоры": r"помидор|томат|кызанак", "баклажан": r"баклажан", "мед": r"\bмед(?:а|е|у|ом)?\b|\bбал\b",
    "конина": r"конин|жылкы", "говядина": r"говядин|сиыр", "баранина": r"баранин", "курица": r"куриц|тауык",
    "морковь": r"морков|\bсабиз", "рис": r"\bрис\w?\b|куриш", "картофель": r"картоф|картош", "соя": r"\bсо(?:я|ю|и|ев\w*)\b", "цитрусовые": r"цитрус|лимон|апельсин|мандарин",
    "клубника": r"клубник|кулпынай", "шоколад": r"шоколад|какао"}.items()]


def food_group(word: str) -> str:
    """«арахис» -> «орехи». Незнакомое слово возвращается как есть."""
    w = fold(word)
    return next((name for pattern, name in _FOOD_ASK if pattern.search(w)), w)


@dataclass(frozen=True, eq=False)       # сравниваем по самому объекту: так подбор в разы быстрее
class Item:
    id: str
    rid: str
    category: str
    name: str
    price: int
    portion: str
    weight: int
    volume: int
    composition: str
    description: str
    hot: bool
    hot_note: str
    role: str
    serves: int
    approx: bool                       # serves оценили по весу
    mismatch: bool
    protein: str
    text: str = field(repr=False)
    in_name: frozenset = field(repr=False)
    in_text: frozenset = field(repr=False)

    @property
    def light(self) -> bool:
        """Полегче по описанию: гриль из курицы и рыбы, салат или суп, без жарки, теста и сладкого."""
        lean = self.role in ("soup", "salad") or self.role == "main" and self.protein in ("курица", "рыба", "морепродукты")
        return lean and not self.mismatch and bool(self.description and _LIGHT.search(self.text)) and not _HEAVY.search(self.text)

    def mentions(self, food: str) -> bool:
        """Упомянут ли продукт. False НЕ значит, что его в блюде нет."""
        return bool(re.search(FOODS.get(food) or r"\b" + re.escape(canon(fold(food))), self.text))


def _build(row: dict) -> Item:
    n, cat = int(row["id"][2:]), fold(row["category"])
    role = _ROLE_FIX.get(n) or next((r for key, r in _ROLE if key in cat), "main")
    name = re.sub(r"\s+", " ", row["name"]).strip()
    if name.isupper():                 # «ОМЛЕТ С СЫРОМ» -> «Омлет с сыром»
        name = name.capitalize()
    text = fold(" ".join([name, row["composition"], row["description"]]))
    in_name = set(tokens(name))
    generic = {"soup": "суп", "salad": "салат", "dessert": "десерт", "drink": "напиток", "breakfast": "завтрак", "bread": "хлеб"}.get(role)
    if generic:
        in_name.add(generic)
    if re.search(r"роллы|японск", cat) and not name.startswith("Онигири"):
        in_name |= {"ролл", "суши"}
    if role != "drink":
        in_name.discard("чай")                    # «Сладости к чаю» это не чай
    if role == "main" and re.search(r"мангал|кебабы", cat):
        in_name |= {"мясо", "шашлык"}
    if role == "drink" and re.search(r"латте|капучино|американо|\bраф\b|эспрессо|кофе", fold(name)):
        in_name.add("кофе")
    protein = next((p for p, pat in (("курица", r"кур(?:иц|ин|оч)|цыпл|чикен|chicken"), ("говядина", r"говя|телят"), ("баранина", r"баран|ягн"),
                                    ("конина", r"конин|казы"), ("рыба", FOODS["рыба"]), ("морепродукты", FOODS["морепродукты"]))
                    for source in [fold(name)] if re.search(pat, source)), "") or next(
        (p for p, pat in (("говядина", r"говя|телят"), ("баранина", r"баран|ягн"), ("курица", r"кур(?:иц|ин)|цыпл"), ("конина", r"конин|казы"),
                          ("рыба", FOODS["рыба"]), ("морепродукты", FOODS["морепродукты"])) if re.search(pat, text)), "")
    protein = protein or row["main_protein_auto"]
    return Item(row["id"], RID[row["restaurant"]], cat, name, row["price_kzt"], row["portion"] or "", row["weight_g"] or 0, row["volume_ml"] or 0,
                row["composition"] or "", (row["description"] or "").strip(), row["spiciness"] == "острое", row["spiciness_note"] or "", role,
                _SERVES.get(n) or _SERVES_BY_WEIGHT.get(n) or 1, n in _SERVES_BY_WEIGHT, n in MISMATCH, protein, text,
                frozenset(in_name), frozenset(in_name | set(tokens(text))))


ITEMS = [_build(row) for row in DATA["menu"]]
BY_ID = {i.id: i for i in ITEMS}

# --- поиск блюд ---------------------------------------------------------
GENERIC = {"суп": "soup", "салат": "salad", "десерт": "dessert", "напиток": "drink", "завтрак": "breakfast"}
_NOT_HEAD = PROTEINS | set("""жарен остр мини детск классическ турецк фирмен овощн маленьк восточн авторск спорт фит нан nan обед сет сэт набор дуэт комбо мясн
афсон саркыт саркыт таксим хан папин номад казан кос али дал тай ред мэр микс mix клаб монстр кроки прованс голд медов ягодн грибн сырн томатн шоколадн
молочн маков англ английск американск испанск грузинск стамбульск скандинавск средиземноморск деревенск баварск норвежск кокосов дубайск сутли уч
каспи каша нежн больш закуск ассорт завтра fast адан айс американ аса аскабак атыра венск греческ жаренн каз касп комб коныр крисп кац мин мишк овощ рисов свит спайс
ташкентск том токи тропическ узбекск фирменн фисташков чечевичн чиз щи таб май пок краб кимч буж броккол шип дари угр вок фиш киндер янн смэш соус америк канад аляск америка канада аляска вулкан голливуд красн национальн коробочк кавказск перс зелен bon ред w
ет балш балиш цыплят товук тавук малин малаг хлебн крем""".split())
HEADS = {tokens(i.name)[0] for i in ITEMS if tokens(i.name)} - _NOT_HEAD
HEADS |= set(GENERIC) | {"кофе", "чай", "шашлык", "бургер", "ролл", "кола", "вода", "сок", "морс", "лимонад", "торт", "пицца", "лагман", "рамен", "лепешка", "люл",
                         "каш", "омлет", "сырник", "круассан", "стейк", "лапш", "паст", "фри", "наггетс", "картофель", "пельмен", "мороженое", "ассорт"}
HEADS.add("суши")
SUGGEST = {"шаурм": "дурум", "шаверм": "дурум", "хот": "донер", "сушк": "десерт", "хинкал": "манты", "пицца": "пицца", "том": "суп"}


@dataclass(frozen=True)
class Found:
    phrase: str
    items: tuple            # точные совпадения, может быть пусто
    near: tuple             # похожее, если точных нет


def search(phrase: str, rid: str | None = None) -> Found:
    q = list(dict.fromkeys(tokens(phrase)))
    pool = [i for i in ITEMS if (rid is None or i.rid == rid) and i.role != "sauce"]
    if not q:
        return Found(phrase, (), ())
    core = [t for t in q if t not in PROTEINS] or q
    exact = [i for i in pool if set(q) <= i.in_name]
    exact += [i for i in pool if core[0] in i.in_name and set(q) <= i.in_text and i not in exact]
    if exact:
        full = [i for i in exact if set(tokens(i.name)) == set(q)]           # «Плов» раньше, чем «Плов праздничный»
        return Found(phrase, tuple(full + [i for i in exact if i not in full]), ())
    head = next((t for t in q if t in HEADS), None) or next((SUGGEST[t] for t in q if t in SUGGEST), None)
    near = [i for i in pool if head in i.in_name] if head else []
    near.sort(key=lambda i: (-len(set(q) & i.in_text), i.price))
    return Found(phrase, (), tuple(near))


_COUNT = _RU | _KZ | {"две": 2, "одну": 1, "одна": 1, "пару": 2}
_ORDER = re.compile(r"\b(?:хочу|хотим|хочется|закаж\w+|заказать|дайте|можно|принесите|привезите|есть ли|есть|возьм\w+|добавь\w*|нужн\w+|буд[уе]м?|продай\w*|керек|бар ма)\b")
_FILLER = set("""маган бизге тамак адамга бериниз беринизши калаймын калаймыз керек бар тагы скорее быстрее скорей пораньше попозже ладно тогда именно что нибудь то какой нибуд какую поесть покушать еда еды еду еде заказ заказать доставк доставка самовывоз ресторан меню пожалуйста сегодня завтра сейчас вечером утром срочно
быстро вкусн вкусное вкусного сытн сытное легк легкое недорог недорогое дешев дешевое дорог человек персон гост компани бюджет тенге тг тыс минут час часов часа адрес оплат карт наличн каспи kaspi
город кухн блюд блюдо порци острое острого остр неостр неострое скидк скидка цен цена инструкц инструкции оператор менеджер другое другой вариант еще тоже все всё ничего подешевле
сем семь семья семьей дет детей ребенок ребенку друг друзья друзей муж жена офис праздник день рождения ужин обед обеда перекус детск емес мазир меню состав дорого доставить нового полезн полезное легко полегче диетическ диетическое низкокалорийн низкокалорийное правильн питани питание диет диету калори калории ккал чего чем чему сытного недорогого вкусного вкусненьк вкусненького легкого полезного компания компании просто очень только давай давайте спасибо привет здравствуйте
азиатск казахск узбекск турецк итальянск европейск японск корейск китайск фастфуд нормальн хорош хорошее посоветуй посоветуйте предложи нибудь""".split())


NAMES = {       # «нан» по-казахски хлеб, поэтому пекарню узнаём по латинскому или полному названию
    "afsona_family": r"(?:afsona|афсон\w*) (?:family|фэмили|фемили|фамили)", "afsona": r"\bafsona|\bафсон\w*", "taksim": r"\btaksim|\bтаксим\w*",
    "wokpoint": r"\bwok ?point|\bвок ?поинт\w*", "friday": r"\bfriday\b|\bфрайд[еэ]\w*", "nan": r"\bnan(?: cakes\W{0,3}bakes)?\b|\bнан кейк\w*",
    "sarqyt": r"\bsarqyt|\bсарк[ыи]т\w*", "travelers": r"\btravell?er\S*(?: coffee)?|\bтр[еэ]вел\w*(?: коф\w*)?"}


def find_dishes(text: str) -> list[tuple[str, int | None, str | None]]:
    """Блюда в свободном тексте, запасной путь без модели: [(фраза, количество, ресторан)]."""
    t = fold(text)
    order = list(NAMES)
    for number, pattern in enumerate(NAMES.values()):          # «из Afsona Family» -> «@0»
        t = re.sub(rf"(?:\b(?:из|в|от|с) )?(?:ресторан\w* )?(?:{pattern})", f" @{number} ", t)
    parts = re.split(r"@(\d)", t)
    parts[1::2] = [order[int(number)] for number in parts[1::2]]
    found = [(p, q, None) for p, q in _dishes(parts[0])]
    for rid, chunk in zip(parts[1::2], parts[2::2]):
        new = _dishes(chunk)
        if found and found[-1][2] is None:                     # «плов из Afsona»
            found = [(p, q, r or rid) for p, q, r in found]
            found += [(p, q, None) for p, q in new]
        else:                                                  # «в Afsona плов»
            found += [(p, q, rid if len(parts) == 3 else None) for p, q in new]
    if len(parts) == 3:
        found = [(p, q, r or parts[1]) if parts[0].strip() == "" else (p, q, r) for p, q, r in found]
    return found


def _dishes(text: str) -> list[tuple[str, int | None]]:
    t = re.sub(r"\b(?:без|кроме|не (?:ем|едим|люблю|хочу|любим|переношу)|аллерги\w*\s+(?:на|к))\s+\w+(?:\s+и\s+\w+)?", " ; ", fold(text))
    out: list[tuple[str, int | None]] = []
    flat = t.replace("-", " ")
    for full in _FULL_NAMES:                         # «май тай», «кимчи бейс»: полное название из базы
        if full not in flat:
            continue
        if m := re.search(rf"(?:\b(\d{{1,2}}|{'|'.join(_COUNT)}) )?\b{re.escape(full)}\b", flat):
            out.append((full, (int(m[1]) if m[1].isdigit() else _COUNT[m[1]]) if m[1] else None))
            flat = t = flat.replace(m[0], " ; ")
    words = re.findall(r"[a-zа-я]+(?:-[a-zа-я]+)*|\d+|[,;.!?+\n]", t)
    i = 0
    while i < len(words):
        head = canon(words[i]) if words[i][0].isalpha() else ""
        head = head if head in HEADS or "-" not in words[i] else canon(words[i].split("-")[0])
        follows = words[i + 1] if i + 1 < len(words) else ""
        protein = head in PROTEINS and i + 1 < len(words) and follows.isalpha() and (canon(follows) in HEADS or canon(follows) == "бургер")
        if head == "мясо" and follows == "в" and i + 2 < len(words) and canon(words[i + 2]) in ALL_WORDS:      # «мясо в шубате»
            out.append((" ".join(words[i:i + 3]), None))
            i += 3
            continue
        if not (head in HEADS or protein or "бургер" in words[i]) or (words[i] == "торт" and re.match(r"адам|киси", follows)):
            i += 1
            continue
        before = words[i - 1] if i else ""
        qty = int(before) if before.isdigit() and 0 < int(before) <= 50 else _COUNT.get(before)
        phrase, j = ([words[i], follows], i + 2) if protein else ([words[i]], i + 1)
        while j < len(words) and words[j][0].isalpha():
            w, nxt = words[j], words[j + 1] if j + 1 < len(words) else ""
            c = canon(w)
            if w in ("с", "со", "из", "по") and nxt.isalpha() and canon(nxt) not in _FILLER and nxt not in _SKIP:
                phrase += [w, nxt]
                j += 2
            elif w in ("на", "в") and nxt.isalpha() and canon(nxt) in ALL_WORDS and (w == "в" or canon(nxt) not in HEADS) and nxt not in _COUNT and nxt not in _FILLER:
                phrase += [w, nxt]
                j += 2
            elif w == "и" and nxt.isalpha() and canon(nxt) not in HEADS and canon(nxt) in ALL_WORDS and len(phrase) >= 3:
                phrase += [w, nxt]
                j += 2
            elif (c in ALL_WORDS and c not in _FILLER and w not in _FILLER and w not in _SKIP and w not in _COUNT and (c not in HEADS or c in {"фри", "ролл", "бургер", "кебаб"})):
                phrase.append(w)
                j += 1
            else:
                break
        after = [w for w in words[j:j + 3] if w != ","]            # «самсу, 5 штук»
        if qty is None and len(after) > 1 and after[0].isdigit() and re.match(r"шт|порц", after[1]) and 0 < int(after[0]) <= 50:
            qty = int(after[0])
        out.append((" ".join(phrase), qty))
        i = j
    if not out:                                      # «хочу мяса»
        out = [(w, None) for w in words if canon(w) in {"мясо", "рыба", "курица", "говядина", "баранина", "конина", "лосось"}][:1]
    if not out and (m := _ORDER.search(t)):          # «хочу тирамису», «шаурма есть?»: незнакомое слово рядом с просьбой
        rest = re.split(r"[,;.!?\n]", t[m.end():])[0]
        rest = rest if rest.strip() or len(t.split()) > 5 else t[:m.start()]
        unknown = [w for w in re.findall(r"[a-zа-я]{4,}", rest)
                   if not re.match(r"жеткиз|бала|бирде|алып|кете|нарсе|иш|жей|тапсырыс|ас$", w) and w not in _FILLER and canon(w) not in _FILLER and w not in _SKIP and w not in _COUNT and canon(w) not in PROTEINS]
        if 1 <= len(unknown) <= 2 and not re.search(r"\d", rest):
            out.append((" ".join(unknown), None))
    return out


ALL_WORDS = {t for i in ITEMS for t in i.in_name}
_FULL_NAMES = sorted({n for i in ITEMS for n in [re.sub(r"[^a-zа-я0-9 ]+", " ", fold(i.name)).strip()] if " " in n and len(n) >= 6 and i.role != "sauce"} |
                     {"токпокки", "фунчоза", "голливуд", "филадельфия", "дапанджи", "култегин", "саржайлау"}, key=len, reverse=True)

if __name__ == "__main__":
    import csv
    import sys
    sys.stdout.reconfigure(encoding="utf-8-sig", newline="")
    writer = csv.writer(sys.stdout, delimiter=";")
    writer.writerow(["id", "ресторан", "категория", "название", "роль", "на сколько", "белок", "было в базе", "острое", "описание не о том"])
    old = {r["id"]: r["main_protein_auto"] for r in DATA["menu"]}
    for i in ITEMS:
        writer.writerow([i.id, i.rid, i.category, i.name, i.role, i.serves, i.protein, old[i.id], "да" if i.hot else "", "да" if i.mismatch else ""])
