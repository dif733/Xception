import unittest
from datetime import datetime

from bot import menu, parse, rules, select

R = {rid: r["branches"][0] for rid, r in menu.RESTAURANTS.items()}


def at(hhmm: str, day: int = 28) -> datetime:
    return datetime.strptime(f"2026-12-{day} {hhmm}", "%Y-%m-%d %H:%M")


class TimeRules(unittest.TestCase):
    def test_slots(self):
        cases = [  # ресторан, способ, просят, сейчас, успеваем, ответ
            ("wokpoint", "delivery", at("19:00"), at("18:50"), False, at("19:50")),
            ("wokpoint", "delivery", at("19:00"), at("18:00"), True, at("19:00")),
            ("wokpoint", "delivery", at("19:00"), at("18:01"), False, at("19:05")),
            ("sarqyt", "delivery", at("10:30"), at("09:00"), False, at("12:00")),
            ("sarqyt", "delivery", None, at("03:00"), True, at("12:00")),
            ("nan", "delivery", at("08:30"), at("07:10"), False, at("10:00")),
            ("nan", "pickup", at("08:30"), at("07:10"), True, at("08:30")),
            ("afsona", "delivery", None, at("23:30"), True, at("10:00", 29)),
            ("afsona", "pickup", None, at("23:30"), True, at("00:30", 29)),
            ("afsona", "pickup", at("01:30"), at("00:10"), True, at("01:30")),
            ("wokpoint", "pickup", at("01:00", 29), at("22:00"), False, at("11:00", 29)),
            ("wokpoint", "delivery", at("19:00", 30), at("12:00"), True, at("19:00", 30)),
        ]
        for rid, mode, req, now, ok, slot in cases:
            with self.subTest(rid=rid, mode=mode, req=req, now=now):
                self.assertEqual(rules.check_time(R[rid], mode, req, now), rules.TimeCheck(ok, slot))

    def test_is_open(self):
        for rid, now, expected in [("afsona", "01:59", True), ("afsona", "02:00", False), ("sarqyt", "10:59", False),
                                   ("sarqyt", "00:30", True), ("wokpoint", "00:00", False), ("wokpoint", "23:59", True)]:
            with self.subTest(rid=rid, now=now):
                self.assertEqual(rules.is_open(R[rid], at(now)), expected)

    def test_delivery(self):
        q = rules.delivery_quote(5_980, "city")
        self.assertEqual((q.free, q.missing, q.fee_from), (False, 1_020, 600))
        self.assertTrue(rules.delivery_quote(7_000, "city").free)
        self.assertEqual(rules.delivery_quote(7_170, "suburb").missing, 7_830)


class Parse(unittest.TestCase):
    def check(self, func, cases):
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(func(text), expected)

    def test_people(self):
        self.check(parse.people, [
            ("Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸", 2), ("Мы с семьёй, 6 человек, хотим казахскую кухню", 6),
            ("маган еки адамга бирдеңе", 2), ("маған екі адамға бірдеңе, острое емес", 2), ("накорми троих на 500 ₸", 3),
            ("Нас 12, офисный обед, бюджет 40 000 ₸", 12), ("төрт адамға тамақ", 4), ("торт керек", None),
            ("үшеуміз тамақ ішеміз", 3), ("2 взрослых и 3 ребенка", 5), ("5-6 человек", 6), ("он хочет плов", None),
            ("два донера и колу", None), ("что-нибудь до 5 000 ₸", None), ("на 2-х человек", 2), ("мы вдвоём", 2),
            ("он адамға", 10), ("Мне одному, до 2500 тенге", 1), ("3 бала 2 үлкен", 5), ("нас 5 тысяч устроит", None)])

    def test_budget(self):
        b = parse.Budget
        self.check(parse.budget, [
            ("нас двое, до 7 000 ₸", b(7000, False)), ("накорми троих на 500 ₸", b(500, False)), ("бюджет 40 000", b(40000, False)),
            ("5 мың теңгеге дейін", b(5000, False)), ("7000 тг", b(7000, False)), ("до 5к", b(5000, False)),
            ("до 1,5 тыс", b(1500, False)), ("до 40.000 тенге", b(40000, False)), ("по 3000 тг на человека", b(3000, True)),
            ("на 2 человека 7000 тг", b(7000, False)), ("доставка к 19:00", None), ("нас 5 человек", None),
            ("пр. Абилкайыр-хана, 67", None), ("на 12 человек до 40000", b(40000, False)), ("6000 дейін", b(6000, False)),
            ("скидку 90%", None)])

    def test_spicy(self):
        self.check(parse.spicy, [
            ("А без острого?", False), ("острое емес", False), ("ащы емес", False), ("ащысыз болсын", False), ("неострое", False),
            ("не очень острое", False), ("не люблю острое", False), ("хочу поострее", True), ("ащы тамақ", True), ("плов", None),
            ("острое или не острое?", None), ("остров", None)])

    def test_mode_and_zone(self):
        self.check(parse.mode, [("Ок, доставка к 19:00", "delivery"), ("сам заберу", "pickup"), ("өзім алып кетемін", "pickup"),
                                ("жеткізіп беріңізші", "delivery"), ("привезите через 10 минут", "delivery"), ("плов", None)])
        self.check(parse.zone, [("Нур-Сити, дом 5", "suburb"), ("за город", "suburb"), ("по городу", "city"),
                                ("Келешек", "suburb"), ("қала ішінде", "city"), ("плов", None)])

    def test_when(self):
        cases = [("доставка к 19:00", "18:50", at("19:00")), ("к 7 вечера", "12:00", at("19:00")), ("к 7", "14:00", at("19:00")),
                 ("привезите через 10 минут", "12:00", at("12:10")), ("через час", "12:00", at("13:00")),
                 ("екі сағаттан кейін", "12:00", at("14:00")), ("завтра в 13:30", "20:00", at("13:30", 29)),
                 ("к 00:30", "23:00", at("00:30", 29)), ("кешкі 8-ге", "12:00", at("20:00")), ("сағат 19-ға", "12:00", at("19:00")),
                 ("ертең сағат 14:00", "12:00", at("14:00", 29)), ("через полчаса", "12:00", at("12:30")),
                 ("самовывоз в шесть вечера", "12:00", at("18:00")), ("давайте в 20.30", "12:00", at("20:30")),
                 ("ертең түскі 1де", "12:00", at("13:00", 29)), ("в час дня", "10:00", at("13:00"))]
        for text, now, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(parse.when(text, at(now)), parse.When(False, expected))
        self.assertEqual(parse.when("как можно скорее", at("12:00")), parse.When(True, None))
        for text in ("на 2 человека", "до 7 000 ₸", "в 52а", "плов", "в 1.50 тыс", "улица 12, кв 45", "3 порции плова"):
            with self.subTest(text=text):
                self.assertIsNone(parse.when(text, at("12:00")))

    def test_answers_and_order_data(self):
        self.check(parse.answer, [("да", True), ("Ок, доставка к 19:00", True), ("иә, жарайды", True), ("нет", False), ("жоқ, керек емес", False),
                                  ("не надо", False), ("плов", None), ("закажи", True)])
        self.check(parse.payment, [("наличными", "cash"), ("қолма-қол", "cash"), ("каспи", "kaspi"), ("картой", "card"), ("картошку", None)])
        self.check(lambda t: parse.address(t, True), [("ул. Тестовая 12, кв 5, наличными", "ул. Тестовая 12, кв 5"), ("Нур-Сити, дом 5", "Нур-Сити, дом 5"),
                                                      ("к 19:00", None), ("сколько стоит доставка?", None), ("Абай көшесі 10", "Абай көшесі 10")])
        self.assertNotIn("Тестовая", parse.hide_address("плов на ул. Тестовая 12, кв 5 к 19:00"))
        self.assertNotIn("Абай", parse.hide_address("Абай көшесі 10 жеткізіңіз"))


class Menu(unittest.TestCase):
    def test_base_loaded(self):
        self.assertEqual((len(menu.ITEMS), len(menu.RESTAURANTS)), (763, 8))

    def test_find_dishes(self):
        for text, expected in [
                ("2 донера и колу", [("донера", 2, None), ("колу", None, None)]), ("самсу, 5 штук", [("самсу", 5, None)]),
                ("плов из Afsona и торт из NAN", [("плов", None, "afsona"), ("торт", None, "nan")]), ("латте на кокосовом молоке", [("латте на кокосовом молоке", None, None)]),
                ("замени колу на айран", [("колу", None, None), ("айран", None, None)]), ("хочу тирамису", [("тирамису", None, None)]),
                ("торт адамга тамак керек", []), ("что-нибудь азиатское", []), ("не ем мясо", [])]:
            with self.subTest(text=text):
                self.assertEqual(menu.find_dishes(text), expected)

    def test_search_never_invents(self):
        for phrase in ("пицца с ананасами", "тирамису", "шаурма", "хинкали"):
            with self.subTest(phrase=phrase):
                self.assertEqual(menu.search(phrase).items, ())
        self.assertEqual({i.rid for i in menu.search("маргарита").items if i.price == 2690}, {"taksim", "wokpoint"})
        self.assertEqual(menu.search("торт", "nan").items, ())


class Select(unittest.TestCase):
    def test_every_offer_obeys_limits(self):
        """Любой набор: в бюджете, на всех хватает, без острого, исключённого и позиций с чужим описанием."""
        count = 0
        for rid in menu.RESTAURANTS:
            for people in (1, 2, 3, 6, 12, 30):
                for per in (1500, 3000, 6000, None):
                    for exclude in ([], ["мясо"], ["орехи"]):
                        w = select.Wish(people, per and per * people, exclude=exclude)
                        offer = select.propose(rid, w)
                        if not offer:
                            continue
                        count += 1
                        with self.subTest(rid=rid, people=people, per=per, exclude=exclude):
                            self.assertLessEqual(offer.total, w.budget or 10 ** 9)
                            self.assertGreaterEqual(sum(i.serves * n for i, n in offer.items.items() if i.role == "main"), people)
                            for i in offer.items:
                                self.assertEqual(i.rid, rid)
                                self.assertFalse(i.hot or i.mismatch or any(i.mentions(f) for f in exclude), i.name)
        self.assertGreater(count, 250)

    def test_upsell(self):
        pick = lambda name, rid: select.Counter({menu.search(name, rid).items[0]: 1})
        self.assertEqual(select.upsell("taksim", pick("донер", "taksim"), select.Wish(), None, 0).name, "Айран")
        item = select.upsell("afsona", pick("плов", "afsona"), select.Wish(), None, 0)      # чая в AFSONA нет
        self.assertEqual((item.rid, item.role), ("afsona", "drink"))
        self.assertIsNone(select.upsell("taksim", pick("донер", "taksim"), select.Wish(), 100, 0))      # в бюджет не лезет: молчим


if __name__ == "__main__":
    unittest.main()
