"""Проверка 235 пар первого среза, пакетный запуск или живое демо."""
import argparse
import csv
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

import run_batch
import score_cards as sc
from run_batch import require
from storage_adapter import load_jobs, save_annotation

ROOT = Path(__file__).resolve().parents[1]
DEMO = ("2:3", "10:3", "40:6")


def readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def check_slice(db, path):
    """Проверяем содержимое пар, а не только их количество."""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    jobs = {p["pair_id"]: p for _, _, p in load_jobs(db, register_sources=False)}
    splits = dict(db.execute("SELECT pair_id,split_tag FROM pair"))
    types = dict(db.execute("SELECT query,query_type FROM scenario"))
    require(len(rows) == len(jobs) == len(splits) == 235 and
            {r["pair_id"] for r in rows} == jobs.keys(), "Состав 235 пар отличается от JSONL")
    for row in rows:
        pid = row["pair_id"]
        actual = jobs[pid]
        expected = dict(row)
        require(expected.pop("split_tag") == splits[pid] and
                expected.pop("query_type") == types[actual["query"]], f"Изменена группа {pid}")
        expected["constraints"] = [dict(type=c["key"], value=c["value"]) for c in row["constraints"]]
        expected["context"].setdefault("round_date", "2026-12-20")
        require(expected == actual, f"Данные SQLite и JSONL отличаются для пары {pid}")
    require(sum(len(p["constraints"]) for p in jobs.values()) == 135, "Ожидается 135 условий")
    print("JSONL и SQLite совпадают. Проверено 235 пар и 135 условий.")


def choose_host(args):
    """Сначала явно заданный адрес, иначе локальный сервер, включая привязку к Tailscale."""
    host = args.host or os.environ.get("OLLAMA_HOST")
    candidates = [host or "http://127.0.0.1:11434"]
    if not host and shutil.which("tailscale"):
        try:
            ip = subprocess.check_output(["tailscale", "ip", "-4"], text=True,
                                         stderr=subprocess.DEVNULL, timeout=4).strip()
            if ip:
                candidates.append("http://" + ip.splitlines()[0] + ":11434")
        except (OSError, subprocess.SubprocessError):
            pass
    for url in candidates:
        if "://" not in url:
            url = "http://" + url
        args.host = url.replace("://0.0.0.0:", "://127.0.0.1:")
        client = sc.Ollama(args)
        if client.version.startswith(args.model + "@"):
            return client
    raise ValueError("Нет доступа к qwen3:8b. Проверь ollama list, запусти Ollama и укажи --host при необходимости.")


def demo(source, client):
    # Даже для уже оценённой базы каждый показ вызывает Ollama заново.
    with closing(sqlite3.connect(":memory:")) as db:
        source.backup(db)
        db.executescript(run_batch.SCHEMA)
        with db:
            db.execute("DELETE FROM annotation WHERE annotator_kind='llm'")
            db.execute("DELETE FROM llm_attempt")
        jobs = run_batch.tasks(db)
        for i, pid in enumerate(DEMO, 1):
            rid, sid, pair = jobs[pid]
            print(f"\n{i}/3 · {pid} · {pair['context']['platform']} · {pair['query']}")
            print(pair["card"]["raw_text"])
            answer, _ = sc.score_pair(db, client, pair, rid, sid, 1, annotation_writer=save_annotation)
            raw = json.loads(db.execute("SELECT raw_output FROM qwen_scores WHERE pair_id=?", (pid,)).fetchone()[0])
            first = raw.get("before_review", answer)
            print("Qwen · операция", first["operation_score"], "· итог", first["full_match"])
            if "before_review" in raw:
                print("После проверки · операция", answer["operation_score"], "· итог", answer["full_match"])
            print(answer["operation_reason"])
            for c in answer["constraints"]:
                print(c["type"], c["result"], "·", c["reason"])
            gold = db.execute("""SELECT operation_score,full_match FROM annotation
                WHERE pair_id=? AND annotator_kind='gold' AND annotator_id='gold'
                AND rubric_version=?""", (pid, sc.RUBRIC_VERSION)).fetchone()
            if gold:
                print("Gold · операция", gold[0], "· итог", gold[1])
        run_batch.validate(db, jobs, DEMO, client.version, client.settings)
        print("\nТри карточки проверены. Изменения остались только в памяти.")


def compare_review(db, directory):
    """Показываем эффект проверки отдельно от генерации, включая ухудшения."""
    from collections import Counter
    counters = {field: Counter() for field in ("operation", "full_match", "constraints")}

    def update(field, old, new, correct):
        c = counters[field]
        c["total"] += 1
        c["correct_before"] += int(old == correct)
        c["correct_after"] += int(new == correct)
        c["fixed"] += int(old != correct and new == correct)
        c["regressions"] += int(old == correct and new != correct)
        if field == "full_match":
            c["negative_gold"] += int(correct != "exact")
            c["false_exact_before"] += int(correct != "exact" and old == "exact")
            c["false_exact_after"] += int(correct != "exact" and new == "exact")

    before, after = Counter(), Counter()
    changed = 0
    with (directory / "before_review.jsonl").open("w", encoding="utf-8") as raw, \
            (directory / "changes.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out, delimiter=";")
        writer.writerow(["pair_id", "Поле", "До", "После", "Gold", "Причина изменения"])
        for pid, payload, output in db.execute("""SELECT pair_id,result_json,raw_output
                FROM qwen_scores ORDER BY CAST(pair_id AS INTEGER), source_rank"""):
            new = json.loads(payload)
            old = json.loads(output).get("before_review", new)
            raw.write(sc.encode(old) + "\n")
            before[old["full_match"]] += 1
            after[new["full_match"]] += 1
            changed += int(old != new)
            gold = db.execute("""SELECT id,operation_score,full_match FROM annotation
                WHERE pair_id=? AND annotator_kind='gold' AND annotator_id='gold' AND rubric_version=?""",
                (pid, sc.RUBRIC_VERSION)).fetchone()
            expected = {}
            if gold:
                expected = dict(db.execute("""SELECT constraint_key,result FROM annotation_constraint
                                               WHERE annotation_id=?""", (gold[0],)))
                expected.update(operation=gold[1], full_match=gold[2])
            fields = [
                ("operation", str(old["operation_score"]), str(new["operation_score"]), new["operation_reason"]),
                ("full_match", old["full_match"], new["full_match"], "Пересчёт по операции и условиям"),
            ]
            original = {x["type"]: x["result"] for x in old["constraints"]}
            for item in new["constraints"]:
                key = item["type"]
                fields.append((key, original[key], item["result"], item["reason"]))
            for key, x, y, reason in fields:
                if gold:
                    update(key if key in ("operation", "full_match") else "constraints", x, y, expected[key])
                if x != y:
                    writer.writerow([pid, key, x, y, expected.get(key, ""), reason])
    report = dict(pairs=sum(before.values()), changed_pairs=changed,
                  full_match_before=before, full_match_after=after, gold=counters)
    (directory / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n",
                                                encoding="utf-8")
    print("Изменены оценки у", changed, "пар из", sum(before.values()))
    for field, counts in counters.items():
        if counts["total"]:
            print(field, "до", counts["correct_before"], "после", counts["correct_after"],
                  "из", counts["total"], "ухудшений", counts["regressions"])


def export_results(path, directory):
    """Отдельные файлы для коллег. Сверку выполняет штатный скрипт PashaBranch."""
    evaluator = ROOT / "storage/evaluate_llm.py"
    with tempfile.TemporaryDirectory(dir=directory) as tmp, readonly(path) as db:
        tmp = Path(tmp)
        rows = db.execute("""SELECT pair_id,result_json FROM qwen_scores
                             ORDER BY CAST(pair_id AS INTEGER), source_rank""").fetchall()
        require(len(rows) == len({r[0] for r in rows}) == 235, "Ожидается один прогон на 235 парах")
        (tmp / "scores_235.jsonl").write_text("".join(r[1]+"\n" for r in rows), encoding="utf-8")
        compare_review(db, tmp)
        if evaluator.is_file() and db.execute("SELECT 1 FROM annotation WHERE annotator_kind='gold'").fetchone():
            subprocess.run([sys.executable, "-X", "utf8", str(evaluator), "--db", str(path),
                            "--output", str(tmp / "evaluation.json")], check=True)
            data = db.execute("""
                SELECT p.pair_id,s.platform,s.query,c.name,g.operation_score,m.operation_score,
                       g.full_match,m.full_match,g.operation_reason,m.operation_reason,g.id,m.id
                FROM annotation g JOIN annotation m USING(pair_id) JOIN pair p USING(pair_id)
                JOIN snapshot s ON s.id=p.snapshot_id
                JOIN card c ON c.snapshot_id=p.snapshot_id AND c.source_rank=p.source_rank
                WHERE g.annotator_kind='gold' AND g.annotator_id='gold' AND g.rubric_version=?
                  AND m.annotator_kind='llm' AND m.rubric_version=g.rubric_version
                  AND m.validation_status IN ('valid','retried_valid') AND p.split_tag='double_check_25'
                ORDER BY s.id,p.source_rank""", (sc.RUBRIC_VERSION,)).fetchall()
            require(len(data) == len({r[0] for r in data}) == 61, "Ожидается 61 пара с gold")

            def flags(aid):
                return ", ".join(f"{k}={v}" for k, v in db.execute(
                    "SELECT constraint_key,result FROM annotation_constraint WHERE annotation_id=? ORDER BY 1",
                    (aid,)))

            with (tmp / "qwen_vs_gold.csv").open("w", encoding="utf-8-sig", newline="") as out:
                writer = csv.writer(out, delimiter=";")
                writer.writerow(("pair_id", "Площадка", "Запрос", "Исполнитель", "Операция gold",
                                 "Операция после проверки", "Итог gold", "Итог после проверки", "Причина gold", "Причина после проверки",
                                 "Условия gold", "Условия после проверки", "Расхождения"))
                for row in data:
                    g, m = flags(row[-2]), flags(row[-1])
                    diff = [k for k, x, y in (("операция", row[4], row[5]), ("итог", row[6], row[7]),
                                               ("условия", g, m)) if x != y]
                    values = (*row[:-2], g, m, ", ".join(diff))
                    writer.writerow(["'" + v if v.lstrip().startswith(("=", "+", "-", "@")) else v for v in values])
        for file in tmp.iterdir():
            file.replace(directory / file.name)
    print("Результаты сохранены в", directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "data/project.sqlite")
    parser.add_argument("--host", help="Адрес Ollama, например http://127.0.0.1:11434")
    parser.add_argument("--timeout", type=int, default=90)
    parser.set_defaults(model="qwen3:8b", max_tokens=192)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true")
    mode.add_argument("--check-input", "--dry-run", action="store_true")
    args = parser.parse_args()
    require(args.timeout > 0, "Таймаут должен быть положительным")
    require(args.db.is_file(), f"База не найдена. Проверь путь {args.db}")
    with readonly(args.db) as source:
        check_slice(source, ROOT / "data/first_slice/pairs.jsonl")
        if args.check_input:
            return
        if not args.demo:
            require(not source.execute("SELECT 1 FROM annotation WHERE annotator_kind='llm'").fetchone(),
                    "Для нового запуска нужна входная база без оценок LLM.")
            if source.execute("SELECT 1 FROM sqlite_master WHERE name='llm_attempt'").fetchone():
                require(not source.execute("SELECT 1 FROM llm_attempt").fetchone(),
                        "Для нового запуска нужна база без кэша LLM.")
        client = choose_host(args)
        if args.demo:
            return demo(source, client)
    print("Оценка на рабочей копии. Для продолжения после обрыва повтори ту же команду.")
    directory = run_batch.main(["--db", str(args.db), "--host", args.host, "--model", args.model,
                                "--timeout", str(args.timeout)])
    export_results(directory / "project.sqlite", directory)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Остановлено. Для продолжения повтори команду.")
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        sys.exit(f"Ошибка — {exc}")
