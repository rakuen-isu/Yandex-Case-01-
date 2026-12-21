"""Convert one ODS sheet to the query -> URL format used by parser.cpp."""
import argparse
import json
from pathlib import Path
from urllib.parse import quote, urlparse
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
HREF = "{http://www.w3.org/1999/xlink}href"
YANDEX = "https://uslugi.yandex.ru/2-saint-petersburg/category?text="
GIS = "https://2gis.ru/spb/search/"
REPEAT = ("S01", "S04", "S06", "S08", "S11", "S12", "S19", "S21")


def expanded(original, count):
    """Derive search phrases from the operations and constraints of S01–S24."""
    # Согласование «срочный/срочная/срочное» с названием услуги.
    operations = {
        "S03": "Срочный", "S04": "Срочный", "S05": "Срочная",
        "S06": "Срочная", "S09": "Срочная", "S10": "Срочная",
        "S15": "Срочное", "S16": "Срочное", "S17": "Срочная",
        "S18": "Срочное", "S19": "Срочная",
    }
    queries = dict.fromkeys(original.values())
    cities = (" в Санкт-Петербурге", " в СПб")
    for location in ("", *cities, " в частном доме", " на даче"):
        if location in cities:
            for code in ("S11", "S12", "S14"):
                queries[original[code] + location] = None
        for code, adjective in operations.items():
            place = location
            if code == "S03":
                place = {" в частном доме": " в частный дом", " на даче": " на дачу"}.get(location, location)
            services = [original[code]]
            if code == "S05":
                services.append(original[code] + " Grohe")  # Бренд смесителя из S19.
            for service in services:
                urgent = adjective + " " + service[0].lower() + service[1:]
                for phrase in (service + place, service + place + " недорого", urgent + place):
                    queries[phrase] = None
        queries[original["S01"] + location] = None
        queries[original["S01"] + location + " недорого"] = None
    if len(queries) < count:
        raise ValueError(f"Недостаточно уникальных запросов для расширения до {count}")
    return list(queries)[:count]


def cells(row):
    for cell in row:
        if cell.tag not in (TABLE + "table-cell", TABLE + "covered-table-cell"):
            continue
        value = " ".join("".join(p.itertext()) for p in cell.iter(TEXT + "p")).strip()
        link = next((a.get(HREF) for a in cell.iter(TEXT + "a") if a.get(HREF)), "")
        for _ in range(int(cell.get(TABLE + "number-columns-repeated", "1"))):
            yield value, link


def from_ods(parser, args, use_ids):
    query_column = (args.query if args.query is not None else "B" if args.prefix else "A").upper()
    columns = [query_column, query_column if args.prefix else args.url.upper()]
    if any(len(x) != 1 or not 'A' <= x <= 'Z' for x in columns) or args.start < 1:
        parser.error("Укажи буквы столбцов A–Z и номер строки от 1")
    q, u = [ord(x) - ord('A') for x in columns]
    try:
        with ZipFile(args.file) as archive:
            root = ET.fromstring(archive.read("content.xml"))
    except (OSError, KeyError, ET.ParseError, BadZipFile) as error:
        parser.error(f"Не удалось прочитать таблицу {args.file}: {error}")
    sheets = list(root.iter(TABLE + "table"))
    sheet = next((s for s in sheets if args.sheet is None or s.get(TABLE + "name") == args.sheet), None)
    if sheet is None:
        parser.error("Листы: " + ", ".join(s.get(TABLE + "name", "") for s in sheets))
    scenarios = {}
    original = {}
    number = 0
    for row in sheet.iter(TABLE + "table-row"):
        repeat = int(row.get(TABLE + "number-rows-repeated", "1"))
        number += repeat
        if number < args.start:
            continue
        values = cells(row)
        data = [next(values, ("", "")) for _ in range(max(q, u) + 1)]
        query = data[q][0]
        if args.prefix:
            if not query:
                continue
            if use_ids:
                code = data[0][0]
                if code in original:
                    parser.error(f"Строка {number}: повтор номера {code}")
                original[code] = query
            url = args.prefix + quote(query, safe="")
        else:
            url = data[u][1] or data[u][0]
            if not query and not url:
                continue
            address = urlparse(url)
            if not query or address.scheme != "https" or address.hostname != "uslugi.yandex.ru":
                parser.error(f"Строка {number}: нужны запрос и HTTPS-ссылка на uslugi.yandex.ru")
        if query in scenarios or number - max(number - repeat + 1, args.start) + 1 > 1:
            parser.error(f"Строка {number}: повтор запроса {query}")
        scenarios[query] = url
    if not scenarios:
        parser.error("Не найдено ни одной пары запрос — URL")
    return scenarios, original


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, help="Исходная ODS (для --expand/--repeat8 необязательна)")
    parser.add_argument("--sheet", help="Название листа, по умолчанию первый")
    parser.add_argument("--query", help="Столбец запроса, по умолчанию B для поиска и A для готовых ссылок")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--search", dest="prefix", action="store_const", const=YANDEX,
                        help="Сформировать URL поиска Яндекс Исполнителей по Санкт-Петербургу")
    source.add_argument("--2gis", dest="prefix", action="store_const", const=GIS,
                        help="Сформировать URL поиска 2ГИС по Санкт-Петербургу")
    source.add_argument("--url", default="B", help="Столбец URL Яндекс Исполнителей")
    subset = parser.add_mutually_exclusive_group()
    subset.add_argument("--expand", type=int, metavar="N", help="Расширить S01–S24 до 100–200 запросов")
    subset.add_argument("--repeat8", action="store_true", help="Выбрать 8 сценариев для повторного среза")
    parser.add_argument("--start", type=int, default=2, help="Первая строка данных")
    parser.add_argument("--out", type=Path, default=Path("scenarios.json"))
    args = parser.parse_args()
    use_ids = args.expand is not None or args.repeat8
    if use_ids and not args.prefix:
        parser.error("--repeat8 и --expand требуют --search или --2gis")
    if args.expand is not None and not 100 <= args.expand <= 200:
        parser.error("--expand принимает число запросов от 100 до 200")
    if args.file is None and not use_ids:
        parser.error("Укажите файл ODS или режим --expand / --repeat8")
    if args.file:
        scenarios, original = from_ods(parser, args, use_ids)
    if use_ids:
        reference = Path(__file__).with_name("scenarios.json")
        if not reference.is_file():
            parser.error("Для сверки S01–S24 нужен исходный scenarios.json рядом со скриптом")
        queries = json.loads(reference.read_text(encoding="utf-8"))
        expected = {f"S{i:02}": q for i, q in enumerate(queries, 1)}
        if len(queries) != 24 or (args.file and original != expected):
            parser.error("Нужна исходная таблица Scenarios.ods с номерами S01–S24 в A и запросами в B (--query B)")
        if args.repeat8:
            selected = [expected[code] for code in REPEAT]
        else:
            selected = expanded(expected, args.expand)
        scenarios = {query: args.prefix + quote(query, safe="") for query in selected}
    try:
        with args.out.open("x", encoding="utf-8") as out:
            json.dump(scenarios, out, ensure_ascii=False, indent=2)
            out.write("\n")
    except OSError as error:
        parser.error(f"Не удалось создать новый файл {args.out}: {error}")
    print(f"{args.out}: {len(scenarios)} запросов, уникальных URL: {len(set(scenarios.values()))}")


if __name__ == "__main__":
    main()
