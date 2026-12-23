"""Проверка оснований ответа Qwen по разделам 2–4 методики 1.1.

Только текст карточки и план запроса. В этом модуле нет доступа к gold,
позициям, идентификаторам, площадке, данным других карточек или SQLite.
"""
import re

VERSION = "evidence-1.1"


def rx(pattern):
    return re.compile(pattern, re.I)


# Убираем лишь продублированное в начале описания имя. Цитаты остаются
# подстроками исходного текста. Никакой нормализации самих цитат.
def body(card):
    text = card["raw_text"].strip()
    name = card.get("name", "").strip()
    if name and text.casefold().startswith(name.casefold()) and (
            len(text) == len(name) or not text[len(name)].isalnum()):
        return text[len(name):].lstrip(" ·|—-")
    return text


def evidence(quote):
    return [{"path": "card.raw_text", "quote": quote}] if quote else []


# Консервативные проверки для поддерживаемых планов. Не подменяем явные
# отказы и другие области услуг классификацией по ключевым словам.
PLUMBING = rx(r"\b(?:сантехник\w*|смесител\w*|ванн[аыуеой]*|труб\w*|раковин\w*|сч[её]тчик\w*)\b")
MACHINE = rx(r"\b(?:стиральн\w*|посудомоечн\w*)\s+машин\w*\b")
SPECIFIC_DEVICE = rx(r"\b(?:стиральн\w*|посудомоечн\w*|посудомо[йе]\w*|стиралк\w*|"
                     r"сма|пмм|холодильник\w*|сушильн\w*|кондиционер\w*)\b")
GENERIC_DEVICE = rx(r"\b(?:бытов\w+\s+)?техник[аиуеой]+\b")
DIRECTORY = rx(r"\b(?:магазин\w*|бутик\w*|сервисный центр|выездной сервис|филиал\w*|"
               r"компани[яи]|предприяти[ея]|системы (?:отопления|водоснабжения)|"
               r"водоснабжение|закрыто|доставка|оценок|оценки)\b")
ACTION = rx(r"\b(?:установ\w*|устанавлива\w*|монтир\w*|монтаж(?:а|у|ом|е)?|демонтаж\w*|замен\w*|меня[ею]\w*|"
            r"подключ\w*|ремонт(?:а|у|ом|ы|иру\w*)?|почин\w*|чиним|обслужив\w*|"
            r"прочист\w*|устран\w*|диагностик\w*|прокладк\w*|разводк\w*|вызов\w*|"
            r"работ[аы]|услуг[аи]|сантехник|отремонтиру\w*|засор\w*|автоэлектрик\w*|эвакуатор\w*)\b")
REFUSAL = rx(r"\b(?:не\s+(?:выполня\w*|предоставля\w*|дела\w*|оказыва\w*|занима\w*|"
             r"устанавлива\w*|меня\w*|подключа\w*|ремонтиру\w*|производ\w*|осуществля\w*)|"
             r"отказ\w*|только\s+продаж\w*|без\s+(?:монтажа|установки|подключения))\b")
INSTALL = rx(r"\b(?:монтаж(?:а|у|ом|е)?|установ\w*|монтир\w*)\b")
REPLACE = rx(r"\b(?:замен\w*|меня[ею]\w*|поменя\w*|перемонтаж\w*)\b")
GENERIC_MOUNT = rx(r"\b(?:монтаж|установка)\s+(?:сантехнического\s+оборудования|сантехники)\b")
PLUMBER = rx(r"\b(?:сантехник(?:а|у|ом|ой|е)?|сантехническ\w*\s+(?:работ\w*|услуг\w*)|"
             r"вызов\w*|выез\w*|на дом\w*)\b")
FIXTURE = rx(r"\b(?:демонтаж|монтаж|установка|замена|ремонт)\s+"
             r"(?:ванн\w*|унитаз\w*|труб\w*|раковин\w*|смесител\w*|сантехнического оборудования)\b")
OBJECTS = (
    (rx(r"смесител"), rx(r"\b(?:смесител\w*|кран(?:а|ы|ов|ом|у)?|термостат\w*)\b")),
    (rx(r"ванн"), rx(r"\b(?:ванн(?:а|у|ы|е|ой|ами|ах)?|джакузи|купел\w*)\b")),
    (rx(r"труб"), rx(r"\b(?:труб\w*|водопровод\w*)\b")),
    (rx(r"сч[её]тчик"), rx(r"\b(?:(?:водо)?сч[её]тчик\w*|водомер\w*|прибор\w* уч[её]та)\b")),
)


PIPE_LAYING = rx(r"\bпрокладк(?:а|и|у|е|ой)\s+(?:водопровод\w*\s+)?(?:труб\w*|водопровод\w*)\b")
HOOKUP = rx(r"\b(?:подключ\w*|монтаж\w*|установ\w*|монтир\w*|подсоедин\w*|соединя\w*)\b")
DEVICES = (
    rx(r"\b(?:стиральн\w*|стиралк\w*|сма)\b"),
    rx(r"\b(?:посудомоечн\w*|посудомо[йе]\w*|пмм)\b"),
)


def related_repair(text, obj):
    """Ремонт нужной машины и монтаж другой не доказывают её подключение."""
    wanted, other = DEVICES if DEVICES[0].search(obj) else DEVICES[::-1]
    repair = None
    other_install = False
    for part in re.split(r"[.!?;·|\n]+", text):
        if HOOKUP.search(part):
            # Совместное перечисление, местоимение или неявный объект:
            # не переопределяем вывод модели при неоднозначной привязке.
            if wanted.search(part) or not other.search(part):
                return None
            other_install = True
        elif wanted.search(part):
            start = re.search(r"\bремонт(?:а|у|ом|е|ируем|ирую)?\b", part, re.I)
            if start and wanted.search(part, start.end()):
                repair = part[start.start():].strip()
    return repair if other_install else None


def check_operation(card, action, obj, op):
    text = body(card)
    score = op["operation_score"]
    if score == "unknown" or REFUSAL.search(text):
        return op

    def change(value, why, quote=None):
        if score == value:
            return op
        return dict(operation_score=value, operation_reason=why, operation_evidence=evidence(quote))

    if not (MACHINE.search(obj) or PLUMBING.search(obj)):
        return op
    if not text:
        return change("unknown", "В описании указано только имя исполнителя.")
    if DIRECTORY.search(text) and not ACTION.search(text):
        return change("unknown", "Вид организации, товары и перечень систем не подтверждают выполнение работы.")
    if score == 0:
        return op
    if MACHINE.search(obj) and GENERIC_DEVICE.search(text) and not SPECIFIC_DEVICE.search(text):
        return change("unknown", "Указана техника в целом. Нужный вид машины не подтверждён.")
    # Отдельная услуга в перечне может быть явно указана и в карточке магазина.
    # Не переносим её на другую технику, запчасть или операцию.
    if score == 1 and action.casefold() == "ремонт" and MACHINE.fullmatch(obj):
        stem = obj.casefold().split()[0][:-2]
        explicit = re.search(r"\bремонт\s+" + re.escape(stem) +
                             r"(?:ой|ых)\s+машин(?:ы)?(?=\s*(?:[·|;]|[.]?\s*\Z))", text, re.I)
        if explicit and not re.search(
                r"\b(?:не|нет|только|кроме|запчаст\w*|курс\w*|обучени\w*|ваканси\w*|ищу|нужен|без)\b", text, re.I):
            return change(2, "Ремонт нужной техники прямо указан в перечне услуг.", explicit.group())
    # Для замены без указания прибора нет оснований даже для оценки 1.
    target = next((pattern for key, pattern in OBJECTS if key.search(obj)), None)
    generic = GENERIC_MOUNT.search(text)
    if (target and generic and not target.search(text) and REPLACE.search(action)
            and not REPLACE.search(text)):
        return change("unknown", "Общий монтаж не подтверждает замену или тип прибора.")
    if score != 2:
        return op

    if action.casefold() == "подключение" and MACHINE.fullmatch(obj):
        repair = related_repair(text, obj)
        if repair:
            return change(1, "Для нужной техники указан ремонт. Установка относится к другой машине.", repair)


    # Если объявлен только отдельный вид работ, вызов мастера остаётся неподтверждённым.
    service = FIXTURE.search(text)
    if "вызов" in action.casefold() and service and not PLUMBER.search(text):
        return change(1, "Указана смежная работа. Вызов сантехника не подтверждён.", service.group())

    if target is None:
        return op
    if generic and not target.search(text) and INSTALL.search(action):
        return change(1, "Указан общий монтаж сантехники. Конкретный прибор не назван.", generic.group())
    if REPLACE.search(action) and not REPLACE.search(text):
        laying = PIPE_LAYING.search(text)
        if laying and re.search(r"\bтруб", obj, re.I) and not re.search(
                r"\b(?:демонтаж\w*|сняти\w*|вместо|обновлени\w*|стар\w*)\b", text, re.I):
            return change(1, "Указана прокладка труб. Замена существующих труб не подтверждена.", laying.group())
        for part in re.split(r"[.!?;\n]+", text):
            if INSTALL.search(part) and target.search(part):
                return change(1, "Монтаж на нужном объекте подтверждён. Замена не указана.", part.strip())
    return op


HOURS = rx(r"\b(?:закрыт[оаы]?|открыт[оаы]?|откроется|режим работы|часы работы)\b")
ADDRESS = rx(r"\b(?:улиц\w*|проспект\w*|переул\w*|шоссе|набережн\w*|площадь|офис\w*|"
             r"адрес|ул\.|пр-т|пер\.)\s*[^;.!?\n]{0,55}\d")
AREA = rx(r"\b(?:выезжа\w*|выезд\w*|обслужива\w*|работа(?:ю|ем|ет)\s+(?:только\s+)?(?:в|по|на)|"
          r"оказыва\w* услуги|территори\w* обслуживания|зона обслуживания|по всему городу|"
          r"только в|за пределами|не работаем|не работаю)\b")
TIME = rx(r"\b(?:срочн\w*|выезжа\w*|приед\w*|прибуд\w*|выполн\w*|срок\w*|"
          r"в день|через|в течение|не ранее|не раньше|сегодня|только через)\b")
EXCLUSION = rx(r"\b(?:кроме|исключ\w*|только|исключительно|не|без|отказ\w*)\b")
ALL_BRANDS = rx(r"\b(?:все\w*|люб\w+)\s+(?:марк\w*|бренд\w*|производител\w*)\b")


def check_condition(card, item):
    kind, result = item["type"], item["result"]
    if result == "unknown":
        return item
    text = body(card)

    def unknown(reason):
        return dict(item, result="unknown", evidence=[], reason=reason)

    if kind in {"city", "district"} and not AREA.search(text):
        if ADDRESS.search(text) or HOURS.search(text):
            return unknown("Адрес и график организации не устанавливают территорию обслуживания.")
    if kind == "deadline" and HOURS.search(text) and not TIME.search(text):
        return unknown("График работы не подтверждает срок исполнения заказа и не исключает его.")
    if kind == "brand":
        brand = re.search(r"(?<!\w)" + re.escape(item["value"]) + r"(?!\w)", text, re.I)
        if result == "no" and not EXCLUSION.search(text):
            return unknown("В карточке нет явного ограничения по бренду.")
        if result == "yes" and not (brand or ALL_BRANDS.search(text)):
            return unknown("Нет подтверждения для нужного бренда или всех марок.")
    return item


def review(pair, operation, conditions):
    card = pair["card"]
    revised = check_operation(card, pair["operation"], pair["object"], operation)
    checked = [check_condition(card, item) for item in conditions]
    return revised, checked
