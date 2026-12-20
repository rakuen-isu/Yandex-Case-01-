"""Локальные тесты парсера. Сайты не опрашиваются."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import fcntl
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote
import zipfile

ROOT = Path(__file__).resolve().parent
CHECK = [sys.executable, ROOT / "check_snapshot.py"]
CONVERT = [sys.executable, ROOT / "scenarios_from_ods.py"]
FIELDS = {"city", "source_url", "parsed_at", "status", "top5", "ads"}
CARD = {"source_rank", "name", "profile_url", "raw_text"}


def card(n, ad=False):
    label = "<span>Реклама,</span>" if ad else ""
    return (f'<div class="WorkerCard"><a href="/profile/{n}" aria-label="Мастер {n}">'
            f'Мастер {n}</a>{label}<p>Ремонт стиральных машин</p></div>')


def run(args, cwd, code=0):
    r = subprocess.run(args, cwd=cwd, encoding="utf-8", capture_output=True, timeout=90)
    assert r.returncode == code, (args, r.returncode, r.stdout, r.stderr)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def snapshot(folder, platform="yandex", parent="snapshots"):
    path, = (folder / parent / platform).iterdir()
    return path


def ranks(record, status, top, ads):
    assert set(record) == FIELDS and record["status"] == status, record
    assert [v["source_rank"] for v in record["top5"]] == top, record
    assert [v["source_rank"] for v in record["ads"]] == ads, record
    assert all(set(c) == CARD for c in record["top5"] + record["ads"])


def test_html(binary, folder):
    for name, body, status, top, ads in [
        ("short", card(1)+card(2, True)+card(3), "ok", [1, 3], [2]),
        ("ad-late", "".join(card(x, x in (1, 8)) for x in range(1, 10)), "ok", [2, 3, 4, 5, 6], [1, 8]),
        ("all-ads", card(1, True), "ok", [], [1]),
        ("ordinary", card(1).replace("Ремонт", "Реклама в описании"), "ok", [1], []),
        ("empty", "<p>Ничего не найдено</p>", "empty", [], []),
        ("hidden", '<template>Ничего не найдено</template><div hidden>Вы робот?</div>', "parse_error", [], []),
        ("hidden-ad", '<div style="display: none">' + card(2, True) + '</div>' + card(3), "ok", [1], []),
        ("captcha", '<form action="/showcaptcha"><p>Вы не робот?</p></form>', "captcha", [], []),
        ("malformed", '<div class="WorkerCard"><p>без ссылки</p></div>', "parse_error", [], []),
        ("profile", card(1).replace("/profile/1", "/profile/"), "parse_error", [], []),
        ("unknown", "<div>JS placeholder</div>", "parse_error", [], []),
    ]:
        (folder / "page.html").write_text(f"<html><body>{body}</body></html>", encoding="utf-8")
        run([binary, "page.html"], folder, 0 if status in ("ok", "empty") else 1)
        single = snapshot(folder, parent="single")
        result, = read(single / "result.json").values()
        ranks(result, status, top, ads)
        entry = json.loads((single / "downloads.jsonl").read_text().splitlines()[-1])
        assert entry["status"] == status and entry["raw_file"] == "page.html", name
    print("PASS HTML, ad labels, hidden nodes, short, empty, captcha, errors")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.hits[self.path] += 1
        status = 429 if self.path == "/b" and self.server.hits[self.path] == 1 else 200
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=UTF-8")
        self.end_headers()
        self.wfile.write(("<div>unknown</div>" if self.path == "/d" else card(1)).encode())

    def log_message(self, *args):
        pass


def test_batch(binary, folder, server):
    hits = server.hits
    config = folder / "scenarios.json"
    base = f"http://127.0.0.1:{server.server_port}/"
    scenarios = {x: base+x for x in "abc"}
    write(config, scenarios)
    command = [binary, "--batch", config]
    run(command, folder, 1)
    snap = snapshot(folder)
    path = snap / "result.json"
    checker = CHECK + [snap, "--scenarios", config]
    assert hits == {"/a": 1, "/b": 1}
    records = read(path)
    assert set(records) == {"a", "b"}
    ranks(records["b"], "http_429", [], [])
    run(checker, folder, 1)
    records["a"]["top5"] += [None] * 4
    records["a"]["platform"] = "Яндекс Исполнители"
    write(path, records)
    run(command, folder)
    assert hits == {"/a": 1, "/b": 2, "/c": 1}
    assert read(snap / "result.legacy.json") == records
    records = read(path)
    for result in records.values():
        ranks(result, "ok", [1], [])
    assert len(list((snap / "raw").iterdir())) == 4
    run(checker, folder)
    path.unlink()
    run(command, folder)
    assert read(path) == records
    assert len((snap / "downloads.jsonl").read_text().splitlines()) == 4
    write(config, {"0": base+"0", "c": base+"changed"})
    run(command, folder, 1)
    config.write_text('{"a":"'+base+'a","a":"'+base+'b"}')
    run(command, folder, 1)
    assert hits == {"/a": 1, "/b": 2, "/c": 1}
    write(config, {**scenarios, "d": base+"d"})
    run(command, folder, 1)
    run(command, folder, 1)
    assert hits["/d"] == 1 and read(path)["d"]["status"] == "parse_error"
    run(checker, folder)
    # Обрыв между сохранением исходного ответа и записью журнала.
    log = snap / "downloads.jsonl"
    pending = json.loads(log.read_text().splitlines()[0])
    pending.update(query="e", source_url=base+"e", final_url=base+"e", status="parse_error")
    raw = Path(pending["raw_file"])
    pending["raw_file"] = str(raw.with_name("6.html"))
    (folder / pending["raw_file"]).write_bytes((folder / raw).read_bytes())
    write(snap / "pending.json", pending)
    write(config, {"e": base+"e"})
    run(command, folder)
    assert hits["/e"] == 0 and not (snap / "pending.json").exists()
    run(checker, folder)
    original = read(path)
    damaged = read(path)
    damaged["a"]["top5"] = []
    write(path, damaged)
    run(checker, folder, 1)
    write(path, original)
    fd = os.open(snap, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        run(command, folder, 1)
    finally:
        os.close(fd)
    (folder / raw).write_bytes(b"x" * (folder / raw).stat().st_size)
    run(checker, folder, 1)
    run(command, folder, 1)
    (folder / raw).unlink()
    run(command, folder, 1)
    assert hits == {"/a": 1, "/b": 2, "/c": 1, "/d": 1}
    print("PASS HTTP 429, resume, migration, crash recovery, duplicate keys, lock, raw integrity")


def test_ods(folder, ods):
    with zipfile.ZipFile(folder / "test.ods", "w") as archive:
        archive.writestr("content.xml", """<table:table table:name="Scenarios"
          xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
          xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
          xmlns:xlink="http://www.w3.org/1999/xlink">
          <table:table-row><table:table-cell><text:p>Запрос</text:p></table:table-cell></table:table-row>
          <table:table-row><table:table-cell><text:p>ремонт</text:p></table:table-cell>
          <table:table-cell><text:p><text:a xlink:href="https://uslugi.yandex.ru/2-saint-petersburg/category/test">ссылка</text:a></text:p></table:table-cell></table:table-row>
          <table:table-row table:number-rows-repeated="1000"><table:table-cell table:number-columns-repeated="50"/></table:table-row>
        </table:table>""")
    run(CONVERT + ["test.ods", "--sheet", "Scenarios"], folder)
    assert read(folder / "scenarios.json") == {"ремонт": "https://uslugi.yandex.ru/2-saint-petersburg/category/test"}
    ya, gis = read(ROOT / "scenarios.json"), read(ROOT / "scenarios-2gis.json")
    assert len(ya) == 24 and list(ya) == list(gis)
    for q in ya:
        assert ya[q] == "https://uslugi.yandex.ru/2-saint-petersburg/category?text=" + quote(q, safe="")
        assert gis[q] == "https://2gis.ru/spb/search/" + quote(q, safe="")
    for count, options in [(8, ["--repeat8"]), (24, []), (100, ["--expand", "100"]), (200, ["--expand", "200"])]:
        if not ods and not options:
            continue
        keys = []
        for platform, expected in [("--search", ya), ("--2gis", gis)]:
            out = folder / f"{platform}-{count}.json"
            run(CONVERT + ([ods] if ods else []) + [platform, *options, "--out", out], folder)
            data = read(out)
            assert len(data) == len(set(data.values())) == count
            if count >= 24:
                assert dict(list(data.items())[:24]) == expected
            else:
                assert data.items() <= expected.items()
            keys.append(list(data))
        assert keys[0] == keys[1]
    print("PASS ODS conversion, 24 URLs, repeat 8 and expansion 100/200")


def test_import(binary, folder, gis):
    query = "Услуги сантехника"
    conf = folder / "import.json"
    write(conf, {query: read(ROOT / "scenarios-2gis.json")[query]})
    source = folder / (query + ".html")
    if gis:
        source.write_bytes(gis.read_bytes())
        top, ads = [6, 7, 8, 10, 11], [1, 2, 3, 4, 5, 9]
    else:
        source.write_text('<input enterkeyhint="search" value="Услуги сантехника">' +
                          ''.join(f'<div><div><a href="/spb/firm/{i}"><span><span>{i}</span></span></a>'
                                  '</div>' + ('<span>Реклама</span>' if i == 1 else '') +
                                  '</div>' for i in (1, 2)) + '<footer>Реклама</footer>')
        top, ads = [2], [1]
    run([binary, "--2gis", "--batch", conf], folder, 1)
    run([binary, "--batch", conf], folder, 1)
    command = [binary, "--2gis", "--import", conf, folder, "--captured-on"]
    run(command + ["2026-02-31"], folder, 1)
    run(command + ["2999-01-01"], folder, 1)
    day = datetime.now(timezone.utc).date().isoformat()
    run(command + [day], folder)
    snap = snapshot(folder, "2gis")
    assert snap.name == day
    ranks(read(snap / "result.json")[query], "ok", top, ads)
    run(CHECK + [snap, "--scenarios", conf, "--export-eval", "enriched.json"], folder)
    assert read(folder / "enriched.json")[query]["platform"] == "2ГИС"
    # При наличии текста в форме нельзя присвоить HTML чужому сценарию.
    other = "Замена смесителя"
    write(conf, {other: read(ROOT / "scenarios-2gis.json")[other]})
    (folder / (other + ".html")).write_bytes(source.read_bytes())
    run(command + [day], folder, 1)
    ranks(read(snap / "result.json")[other], "parse_error", [], [])
    print("PASS 2GIS search, ads, offline import, source matching, platform metadata")


def test_replay(binary, folder, source, count, config):
    if not source:
        source = folder / "page.html"
        source.write_text(card(1))
    command = [binary, "--replay", config, source]
    start = time.perf_counter()
    with subprocess.Popen(command, cwd=folder, stdout=subprocess.DEVNULL) as process:
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
        assert process.returncode == 0
    elapsed = time.perf_counter() - start
    run(command, folder)
    snap = snapshot(folder, parent="replays")
    results = read(snap / "result.json")
    assert set(results) == set(read(config))
    assert all(r["status"] == "ok" and r["top5"] for r in results.values())
    assert len((snap / "downloads.jsonl").read_text().splitlines()) == count
    assert len(list((snap / "raw").glob("*.html"))) == count
    assert (snap / "raw" / f"{count}.html").read_bytes() == source.read_bytes()
    run(CHECK + [snap, "--scenarios", config], folder)
    run(CHECK + [snap, "--export-eval", "invalid.json"], folder, 1)
    print(f"PASS replay+resume: {count} queries, first pass {elapsed:.3f} s, peak RSS {usage.ru_maxrss/1024:.1f} MiB")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", nargs="?", type=Path, default=Path("build/parser"))
    parser.add_argument("yandex", nargs="?", type=Path)
    parser.add_argument("profi", nargs="?", type=Path)
    parser.add_argument("--gis", type=Path, help="Сохранённый пилотный HTML 2ГИС с известными рангами")
    parser.add_argument("--ods", type=Path)
    parser.add_argument("--offline", action="store_true", help="Пропустить тест сервера на 127.0.0.1")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        test_html(binary, folder)
        test_ods(folder, args.ods.resolve() if args.ods else None)
        test_import(binary, folder, args.gis)
        if args.profi:
            run([binary, "--profi", args.profi.resolve()], folder)
            record, = read(snapshot(folder, "profi", "single") / "result.json").values()
            assert record["status"] == "ok" and set(record) == FIELDS
            assert record["top5"][0]["profile_url"].startswith("https://profi.ru/profile/")
            print("PASS Profi HTML")
        if not args.offline:
            with HTTPServer(("127.0.0.1", 0), Handler) as server:
                server.hits = Counter()
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    test_batch(binary, folder, server)
                finally:
                    server.shutdown()
        for count in ([24, 100, 200] if args.ods else [200]):
            with tempfile.TemporaryDirectory() as temp:
                test_replay(binary, Path(temp), args.yandex.resolve() if args.yandex else None,
                            count, folder / f"--search-{count}.json")


if __name__ == "__main__":
    main()
