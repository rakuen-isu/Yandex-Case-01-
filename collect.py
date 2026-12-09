import argparse
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent


class Workers(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.cards = []
        self.empty = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if tag == "div" and "WorkerCard" in classes and not self.depth:
            self.card = dict(name="", path="", parts=[], ad=False)
            self.depth = 1
        elif tag == "div" and self.depth:
            self.depth += 1
        if self.depth:
            path = attrs.get("href", "").split("?")[0]
            if tag == "a" and re.fullmatch(r"/profile/[^/#]+/?", path) and attrs.get("aria-label") and not self.card["path"]:
                self.card.update(path=path, name=attrs["aria-label"])
            if any(re.search(r'advert|sponsor', cls, re.I) for cls in classes):
                self.card["ad"] = True

    def handle_data(self, data):
        value = " ".join(data.split())
        if self.depth and value:
            self.card["parts"].append(value)
            if re.match(r"^реклама\b", value, re.I):
                self.card["ad"] = True
        elif value.casefold() in {"ничего не найдено", "исполнители не найдены"}:
            self.empty = True

    def handle_endtag(self, tag):
        if tag == "div" and self.depth:
            self.depth -= 1
            if not self.depth:
                self.cards.append(self.card)


def extract(raw):
    parser = Workers()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    if parser.depth or (not parser.cards and not parser.empty):
        raise ValueError("Не распознана выдача или страница получена не полностью")
    return parser.cards


def normalize(cards):
    organic = 0
    for rank, card in enumerate(cards, 1):
        if not card["path"]:
            raise ValueError(f"Нет ссылки на исполнителя в позиции {rank}")
        if not card["ad"]:
            organic += 1
        yield (rank, None if card["ad"] else organic,
               "https://uslugi.yandex.ru" + card["path"], card["name"],
               " ".join(card["parts"]), card["ad"])
        if organic == 5:
            break


def download(url):
    request = Request(url, headers={"User-Agent": "ITMO-Search-Pilot/1.0", "Accept-Language": "ru"})
    with urlopen(request, timeout=30) as response:
        return response.read(), response.url, response.status


def collect(db, query, spec, day):
    key = (query, "Яндекс Исполнители", "Санкт-Петербург", spec["category"], spec["url"], day)
    with db:
        db.execute("INSERT OR IGNORE INTO snapshot(query,platform,city,category,source_url,round_date,status) VALUES(?,?,?,?,?,?,'pending')", key)
    sid, status, raw = db.execute("SELECT id,status,raw_html FROM snapshot WHERE (query,platform,city,category,source_url,round_date)=(?,?,?,?,?,?)", key).fetchone()
    if status in ("ok", "empty"):
        return status
    if raw is None:
        try:
            raw, url, code = download(spec["url"])
        except (OSError, URLError) as error:
            with db:
                db.execute("UPDATE snapshot SET status='download_error',http_status=? WHERE id=?", (error.code if isinstance(error, HTTPError) else None, sid))
                db.execute("INSERT INTO log(snapshot_id,stage,message) VALUES(?,'download',?)", (sid, str(error)))
            return "download_error"
        finally:
            time.sleep(2)
        with db:
            db.execute("UPDATE snapshot SET raw_html=?,fetched_at=?,final_url=?,http_status=? WHERE id=?", (raw, datetime.now(timezone.utc).isoformat(), url, code, sid))
            db.execute("INSERT INTO log(snapshot_id,stage,message) VALUES(?,'download','ok')", (sid,))
    try:
        rows = list(normalize(extract(raw)))
    except ValueError as error:
        with db:
            db.execute("UPDATE snapshot SET status='parse_error' WHERE id=?", (sid,))
            db.execute("INSERT INTO log(snapshot_id,stage,message) VALUES(?,'parse',?)", (sid, str(error)))
        return "parse_error"
    status = "ok" if rows else "empty"
    with db:
        db.executemany("INSERT INTO card VALUES(?,?,?,?,?,?,?)", [(sid, *row) for row in rows])
        db.execute("UPDATE snapshot SET status=? WHERE id=?", (status, sid))
    return status


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="pilot.sqlite")
    parser.add_argument("--scenarios", type=Path, default=ROOT / "scenarios.json")
    args = parser.parse_args()
    day = datetime.now(timezone.utc).date().isoformat()
    with sqlite3.connect(args.db) as db:
        db.executescript((ROOT / "schema.sql").read_text())
        for query, spec in json.loads(args.scenarios.read_text()).items():
            print(query, collect(db, query, spec, day))
