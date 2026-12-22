"""Проверка среза §7.1 и подготовка отдельной копии для оценки."""
import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

FIELDS = {"city", "source_url", "parsed_at", "status", "top5", "ads"}
CARD = {"source_rank", "name", "profile_url", "raw_text"}
PLATFORMS = {"yandex": "Яндекс Исполнители", "profi": "Профи.ру", "2gis": "2ГИС"}
STATUSES = {"ok", "empty", "captcha", "network_error", "parse_error"}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, f"Повтор ключа JSON: {key!r}")
        result[key] = value
    return result


def read_object(path):
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    check(isinstance(data, dict) and data, f"{path}: нужен непустой словарь")
    return data


def present(value):
    return isinstance(value, str) and bool(value.strip())


def check_url(url, label):
    check(present(url) and not re.search(r"[\s\x00-\x1f]", url), f"{label}: неверный URL")
    parts = urlsplit(url)
    check(parts.scheme in ("http", "https") and parts.hostname and parts.port != 0,
          f"{label}: нужен HTTP(S) URL")


def check_timestamp(value, label):
    check(present(value) and "T" in value, f"{label}: нет даты и времени")
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(moment.tzinfo is not None, f"{label}: нет часового пояса")


def check_raw(folder, entry):
    query = entry["query"]
    if "raw_file" not in entry and entry["status"] == "network_error":
        check("raw_bytes" not in entry and "raw_sha256" not in entry,
              f"{query}: указаны свойства HTML без файла")
        return
    raw = Path(entry["raw_file"])
    # Архив можно переносить, поэтому используем путь внутри переданного среза.
    path = folder / "raw" / raw.name
    check(raw.parent.name == "raw" and path.is_file(), f"{query}: нет исходного HTML {raw}")
    size = path.stat().st_size
    if entry["status"] in ("ok", "empty"):
        check(size > 0, f"{query}: пустой файл {raw}")
    if "raw_bytes" in entry:
        check(type(entry["raw_bytes"]) is int and entry["raw_bytes"] == size,
              f"{query}: не совпадает размер {raw}")
    if "raw_sha256" in entry:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        check(digest.hexdigest() == entry["raw_sha256"], f"{query}: не совпадает SHA-256 {raw}")


def check_attempt(folder, entry, *, verify_raw=True):
    check(isinstance(entry, dict) and present(entry.get("query")), "Запись журнала без запроса")
    query = entry["query"]
    status = entry["status"]
    check(present(status) and (status in STATUSES or re.fullmatch(r"http_[1-5][0-9]{2}", status)),
          f"{query}: неизвестный статус {status!r}")
    check(present(entry["city"]), f"{query}: нет города")
    check_url(entry["source_url"], query)
    check_timestamp(entry["parsed_at"], query)
    if "fetched_at" in entry:
        check_timestamp(entry["fetched_at"], query)

    # В прежних журналах не было идентификатора площадки, режима и даты раунда.
    kind = folder.parent.parent.name
    if kind in ("snapshots", "replays"):
        platform_id = folder.parent.name
        check(platform_id in PLATFORMS, f"Неизвестная площадка {platform_id}")
        check(entry.get("platform_id", platform_id) == platform_id and
              entry.get("platform", PLATFORMS[platform_id]) == PLATFORMS[platform_id],
              f"{query}: площадка расходится с каталогом")
        check(entry.get("round_date", folder.name) == folder.name,
              f"{query}: дата раунда расходится с каталогом")
        if "mode" in entry:
            check((entry["mode"] == "replay") == (kind == "replays"),
                  f"{query}: режим расходится с каталогом")
    if "round_date" in entry:
        check(date.fromisoformat(entry["round_date"]).isoformat() == entry["round_date"],
              f"{query}: неверная дата раунда")
    if "mode" in entry:
        check(entry["mode"] in ("online", "import", "replay"), f"{query}: неверный режим")
    if "source_kind" in entry:
        check(entry["source_kind"] in ("search", "showcase"), f"{query}: неверный тип источника")
    if "unnamed_card_ranks" in entry:
        ranks = entry["unnamed_card_ranks"]
        check(entry.get("platform_id") == "profi" and entry.get("source_kind") == "showcase" and
              status == "ok" and isinstance(ranks, list) and ranks and
              all(type(rank) is int and rank > 0 for rank in ranks) and ranks == sorted(set(ranks)),
              f"{query}: неверные позиции карточек без имени")
    if verify_raw:
        check_raw(folder, entry)


def check_cards(query, record, unnamed):
    top, ads = record["top5"], record["ads"]
    check(isinstance(top, list) and isinstance(ads, list) and len(top) <= 5,
          f"{query}: нужны массивы top5 (до 5 мест) и ads")
    check((record["status"] == "ok") == bool(top or ads),
          f"{query}: карточки не согласуются со статусом {record['status']}")
    ranks = set()
    for group in (top, ads):
        last = 0
        for card in group:
            check(isinstance(card, dict) and set(card) == CARD, f"{query}: формат карточки")
            rank = card["source_rank"]
            check(type(rank) is int and rank > last and rank not in ranks, f"{query}: позиция {rank}")
            check(present(card["name"]) and present(card["raw_text"]),
                  f"{query}: нет имени или текста на позиции {rank}")
            check_url(card["profile_url"], f"{query}, позиция {rank}")
            ranks.add(rank)
            last = rank
    check(ranks.isdisjoint(unnamed), f"{query}: позиция карточки без имени занята")
    ranks.update(unnamed)
    # После пятой органической карточки в результате остаётся только реклама.
    limit = top[-1]["source_rank"] if len(top) == 5 else max(ranks, default=0)
    check(sum(rank <= limit for rank in ranks) == limit, f"{query}: пропуск позиций до {limit}")


def export_for_eval(path, results, attempts):
    # Без контекста score_cards.py подставляет площадку и категорию старого пилота.
    enriched = {}
    for query, record in results.items():
        entry = attempts[query]
        check(entry.get("mode") in ("online", "import") and entry.get("source_kind") == "search",
              f"{query}: для оценки нужна реальная поисковая выдача")
        check(urlsplit(entry["source_url"]).hostname in ("uslugi.yandex.ru", "2gis.ru"),
              f"{query}: тестовый источник нельзя передавать на оценку")
        check(entry.get("platform") in PLATFORMS.values() and present(entry.get("category"))
              and "round_date" in entry, f"{query}: для оценки нужны площадка, категория и дата")
        fields = ("platform", "category", "round_date", "fetched_at")
        enriched[query] = {**record, **{k: entry[k] for k in fields if k in entry}}
    with path.open("x", encoding="utf-8") as output:
        json.dump(enriched, output, ensure_ascii=False, indent=2)
        output.write("\n")


def main(folder, scenarios=None, export_eval=None):
    folder = folder.resolve()
    check(not (folder / "pending.json").exists(), "Есть незавершённая попытка, возобновите сбор")
    results = read_object(folder / "result.json")
    attempts = {}
    with (folder / "downloads.jsonl").open(encoding="utf-8") as log:
        for line in log:
            entry = json.loads(line, object_pairs_hook=unique_keys)
            check_attempt(folder, entry)
            attempts[entry["query"]] = entry
    check(set(attempts) == set(results), "Список запросов в журнале и JSON различается")
    counts = Counter()
    organic = 0
    for query, result in results.items():
        check(isinstance(result, dict) and set(result) == FIELDS,
              f"{query}: поля выдачи не совпадают с 7.1")
        for key in ("status", "parsed_at", "source_url", "city"):
            check(attempts[query][key] == result[key], f"{query}: расходится {key}")
        check_cards(query, result, attempts[query].get("unnamed_card_ranks", []))
        counts[result["status"]] += 1
        organic += len(result["top5"])
    if scenarios is not None:
        expected = read_object(scenarios)
        missing = set(expected) - set(results)
        check(not missing, "Не собраны сценарии: " + ", ".join(sorted(missing)))
        for query, spec in expected.items():
            address = spec["url"] if isinstance(spec, dict) else spec
            check(results[query]["source_url"] == address, f"{query}: URL не совпадает с конфигурацией")
        print("Проверено сценариев из конфигурации:", len(expected))
    if export_eval is not None:
        export_for_eval(export_eval, results, attempts)
        print("Копия для оценки:", export_eval)
    print("Статусы:", dict(counts))
    print("Органических карточек:", organic)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--scenarios", type=Path)
    parser.add_argument("--export-eval", type=Path, metavar="FILE",
                        help="Записать новый JSON с контекстом поискового среза для score_cards.py")
    args = parser.parse_args()
    try:
        main(args.folder, args.scenarios, args.export_eval)
    except (OSError, KeyError, TypeError, ValueError) as error:
        sys.exit(f"Проверка не пройдена: {error}")
