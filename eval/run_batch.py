"""Переносимый запуск оценки на копии общей SQLite и проверка готовой выгрузки."""
import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from collections import Counter
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

import evidence as rules
import score_cards as sc
from storage_adapter import load_jobs, save_annotation

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CODE = ("score_cards.py", "evidence.py", "storage_adapter.py", "schema.sql", "run_scoring.py",
        "run_batch.py", "README.md", "start.sh", "start.cmd", ".gitignore")
SCHEMA = (HERE / "schema.sql").read_text(encoding="utf-8")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def checksum(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot(src, dest):
    """SQLite backup учитывает подтверждённые записи в WAL."""
    require(src.is_file(), f"База не найдена. Проверь путь {src}")
    with closing(sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        with closing(sqlite3.connect(dest)) as copy:
            db.backup(copy)


def integrity(db):
    require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "Ошибка целостности SQLite")
    require(not db.execute("PRAGMA foreign_key_check").fetchone(), "Нарушена связь таблиц")


def tasks(db):
    integrity(db)
    db.executescript(SCHEMA)
    rows = load_jobs(db)
    jobs = {p["pair_id"]: (rid, sid, p) for rid, sid, p in rows}
    require(jobs, "Нет готовых пар. Выполни экспорт пар в storage/export.py.")
    require(len(jobs) == len(rows) == db.execute("SELECT COUNT(*) FROM pair").fetchone()[0],
            "Проверь дубликаты пар, рекламу и статус снимков.")
    return jobs


def pilot_ids(jobs):
    """Сначала покрываем площадки и разные условия, затем добавляем новые запросы."""
    used = set()
    queries = set()
    platforms = Counter()
    selected = []
    features = {}
    for pid, (_, _, pair) in jobs.items():
        keys = {c["type"] for c in pair["constraints"]} or {"без условий"}
        features[pid] = (pair["context"]["platform"], pair["query"], keys)
    for _ in range(min(10, len(jobs))):
        def priority(pid):
            platform, query, keys = features[pid]
            return (-platforms[platform], len(keys - used), query not in queries, len(keys - {"без условий"}))
        pid = max(features, key=priority)
        platform, query, keys = features.pop(pid)
        platforms[platform] += 1
        used.update(keys)
        queries.add(query)
        selected.append(pid)
    return selected


def config(model, settings):
    run_id = sc.digest([sc.PROMPT_VERSION, sc.RUBRIC_VERSION, model, settings])[:16]
    return "ollama:" + model.split("@", 1)[0] + "/" + run_id


def validate(db, jobs, selected, model, settings, complete=False):
    """Проверяем только один запуск. Ранее сделанные оценки остаются в БД."""
    integrity(db)
    who = config(model, settings)
    rows = db.execute("""
        SELECT pair_id,id,operation_score,operation_reason,operation_evidence,full_match,
               validation_status,raw_output
        FROM annotation WHERE annotator_kind='llm' AND annotator_id=? AND model_version=?
           AND prompt_version=? AND rubric_version=?""",
        (who, model, sc.PROMPT_VERSION, sc.RUBRIC_VERSION)).fetchall()
    scores = {r[0]:r for r in rows}
    log = {}
    for pid, payload, params, raw in db.execute("""
        SELECT pair_id, result_json, settings_json, raw_output FROM llm_attempt
        WHERE stage='score' AND validation_status='valid' AND model_version=?
          AND prompt_version=? AND rubric_version=?""",
        (model, "score-" + sc.PROMPT_VERSION, sc.RUBRIC_VERSION)):
        if json.loads(params) == settings:
            require(pid not in log, f"Дубликат в журнале {pid}")
            log[pid] = (json.loads(payload), raw)
    require(len(scores) == len(rows) and log.keys() == scores.keys() <= jobs.keys(),
            "Расхождение между журналом, оценками или парами")
    require(set(selected) <= scores.keys(), "Не хватает оценок выбранных пар")
    if complete:
        require(scores.keys() == jobs.keys(), "Не все пары обработаны")
    count = 0
    matches = Counter()
    for pid in selected:
        _, aid, score, why, evidence, match, status, raw = scores[pid]
        pair = jobs[pid][2]
        require(status in ("valid", "retried_valid"), f"Статус проверки {pid} — {status}")
        operation = dict(operation_score="unknown" if score == "unknown" else int(score),
                         operation_evidence=json.loads(evidence), operation_reason=why)
        cs = db.execute("""SELECT constraint_key,expected_value,result,reason,evidence
                          FROM annotation_constraint WHERE annotation_id=?""", (aid,)).fetchall()
        conditions = {k:dict(type=k, value=v, result=flag, reason=reason, evidence=json.loads(proof))
                      for k,v,flag,reason,proof in cs}
        wanted = pair["constraints"]
        require(len(cs) == len(conditions) == len(wanted) and
                set(conditions) == {c['type'] for c in wanted}, "Неверные условия " + pid)
        result = sc.assemble(pair, operation, [conditions[c['type']] for c in wanted])
        require((result, raw) == log[pid] and match == result["full_match"], "Расхождение " + pid)
        if settings.get("postprocess") == rules.VERSION:
            original = json.loads(raw).get("before_review", result)
            base = {k: original[k] for k in ("operation_score", "operation_reason", "operation_evidence")}
            require(sc.assemble(pair, base, original["constraints"]) == original,
                    "Повреждена оценка до проверки " + pid)
            reviewed = rules.review(pair, base, original["constraints"])
            require(sc.assemble(pair, *reviewed) == result, "Ошибка проверки доказательств " + pid)
        matches[match] += 1
        count += len(cs)
    return {"pairs": len(selected), "constraints": count, "full_match": dict(matches)}


def verify(path):
    """Открываем только базу и отчёт, код из входного ZIP не исполняется."""
    with tempfile.TemporaryDirectory() as td, zipfile.ZipFile(path) as z:
        for member in ("report.json", "data/project.sqlite"):
            require(z.namelist().count(member) == 1, f"В архиве ожидается один {member}")
        report = json.loads(z.read("report.json"))
        require(report["prompt"] == sc.PROMPT_VERSION and report["rubric"] == sc.RUBRIC_VERSION,
                "Версия методики или кода не совпадает с отчётом")
        path_db = Path(td) / "project.sqlite"
        with z.open("data/project.sqlite") as src, path_db.open("wb") as target:
            shutil.copyfileobj(src, target)
        require(checksum(path_db) == report["scored_sha256"], "База не совпадает с отчётом")
        with closing(sqlite3.connect(path_db)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            require(not db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger'").fetchone(),
                    "Неожиданные триггеры в базе")
            jobs = tasks(db)
            result = validate(db, jobs, jobs, report["model"], report["settings"], True)
            require(all(report[k] == v for k,v in result.items()), "Числа в отчёте расходятся с базой")
            ids = report["pilot_ids"]
            require(0 < len(ids) == len(set(ids)) <= len(jobs), "Неверный список пробных пар")
            sample = validate(db, jobs, ids, report["model"], report["settings"])
            require(sample["constraints"] == report["pilot_constraints"] and
                    report["repeat_unchanged"] is True, "Проверь отчёт пробного этапа")
        print(f"Архив проверен. Пар {result['pairs']}, условий {result['constraints']}.", result["full_match"])


def fingerprint(db, sqls):
    h = hashlib.sha256()
    for sql in sqls:
        for row in db.execute(sql):
            h.update(repr(row).encode("utf-8"))
            h.update(b"\n")
    return h.hexdigest()


def protected(db):
    sqls = [f"SELECT * FROM {name} ORDER BY rowid" for name in
            ("scenario", "snapshot", "card", "pair", "log", "batch_run", "batch_counter")]
    sqls += ["SELECT * FROM annotation WHERE annotator_kind <> 'llm' ORDER BY id",
             """SELECT c.* FROM annotation_constraint c JOIN annotation a ON a.id=c.annotation_id
                WHERE a.annotator_kind <> 'llm' ORDER BY c.annotation_id,c.constraint_key"""]
    return fingerprint(db, sqls)


def repeat_state(db):
    return fingerprint(db, [f"SELECT * FROM {name} ORDER BY rowid" for name in
                            ("annotation", "annotation_constraint", "llm_attempt", "source_record")])


def evaluate(db, client, jobs, ids, pilot=False):
    failed = []
    for i, pid in enumerate(ids, 1):
        rid, sid, pair = jobs[pid]
        try:
            result, _ = sc.score_pair(db, client, pair, rid, sid, 1, annotation_writer=save_annotation)
        except (ValueError, TimeoutError) as error:
            print(f"Ошибка {pid} — {error}")
            failed.append(pid)
            if pilot:
                break
            continue
        flags = " ".join(c["type"]+"="+c["result"] for c in result["constraints"])
        print(f"[{i}/{len(ids)}] {pid} · {pair['query']} · {result['operation_score']} {flags} · {result['full_match']}", flush=True)
    require(not failed, "Нет оценки для " + ", ".join(failed))


def deliver(db, directory, report):
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        copy = Path(tmp) / "project.sqlite"
        with closing(sqlite3.connect(copy)) as dst:
            db.backup(dst)
        report["scored_sha256"] = checksum(copy)
        archive = Path(tmp) / "batch.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.write(copy, "data/project.sqlite")
            for name in CODE:
                z.write(HERE/name, "eval/"+name)
            z.writestr("report.json", json.dumps(report, indent=2, ensure_ascii=False))
        verify(archive)
        archive.replace(directory/"FOR_PASHA.zip")


class Tee:
    def __init__(self, stream, log):
        self.stream, self.log = stream, log

    def write(self, text):
        self.log.write(text)
        self.log.flush()
        return self.stream.write(text)

    def flush(self):
        self.stream.flush()
        self.log.flush()


def batch(directory, baseline, source_hash, source_id, client):
    output = directory / "FOR_PASHA.zip"
    if output.exists():
        verify(output)
        print("Уже готово", output)
        return
    work = directory / "project.sqlite"
    if not work.exists():
        baseline.replace(work)
    with closing(sqlite3.connect(work, timeout=15)) as db:
        jobs = tasks(db)
        require(protected(db) == source_hash, "Данные рабочей копии отличаются от исходных")
        ids = pilot_ids(jobs)
        print("Пробная оценка", *ids)
        evaluate(db, client, jobs, ids, True)
        result = validate(db, jobs, ids, client.version, client.settings)
        before = repeat_state(db)
        print("Проверка повторного запуска")
        evaluate(db, client, tasks(db), ids, True)
        require(before == repeat_state(db), "Повтор изменил записи. Полный прогон остановлен.")
        print("Проверка пройдена. Условий", result["constraints"])
        evaluate(db, client, jobs, [pid for pid in jobs if pid not in ids])
        result_all = validate(db, jobs, jobs, client.version, client.settings, True)
        require(protected(db) == source_hash, "Изменились исходные данные или ручные оценки")
        report = dict(model=client.version, prompt=sc.PROMPT_VERSION, settings=client.settings,
                      rubric=sc.RUBRIC_VERSION, finished_utc=datetime.now(timezone.utc).isoformat(),
                      pilot_ids=ids, pilot_constraints=result["constraints"], repeat_unchanged=True,
                      integrity="ok", duplicate_pairs=0, source_tables_unchanged=True,
                      source_snapshot_sha256=source_id, **result_all)
        if hasattr(client, "origin"):
            report["origin"] = client.origin
        report["attempts_by_status"] = dict(db.execute(
            "SELECT validation_status,count(*) FROM llm_attempt GROUP BY validation_status"))
        deliver(db, directory, report)
        print("Готово", output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="База проекта, по умолчанию data/project.sqlite")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-input", "--dry-run", action="store_true", help="Проверить копию без модели")
    mode.add_argument("--verify", type=Path, metavar="ZIP", help="Проверить готовый архив без Ollama")
    parser.add_argument("--host", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="qwen3:8b")
    parser.add_argument("--max-tokens", type=int, default=192)
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args(argv)
    if args.verify:
        require(not args.db, "Для проверки архива укажи только --verify и путь к ZIP")
        verify(args.verify)
        return
    require(args.timeout > 0 and args.max_tokens > 0, "Ожидаются положительные лимиты")
    src = args.db or ROOT/"data/project.sqlite"
    if not args.db and not src.exists() and (ROOT/"project.sqlite").is_file():
        src = ROOT/"project.sqlite"
    require(src.is_file(), f"Укажи --db или положи подготовленную базу в {src}")
    out = HERE/"runs"
    if not args.check_input:
        out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=None if args.check_input else out) as temp:
        baseline = Path(temp)/"input.sqlite"
        snapshot(src, baseline)
        source_id = checksum(baseline)
        with closing(sqlite3.connect(baseline)) as db:
            jobs = tasks(db)
            print("Загружено пар", len(jobs), "· условий", sum(len(p["constraints"]) for _,_,p in jobs.values()))
            print("Пробная группа", *pilot_ids(jobs))
            source_hash = protected(db)
        if args.check_input:
            return
        client = sc.Ollama(args)
        require(client.version.startswith(client.model+"@"),
                f"Проверь Ollama по адресу {args.host} и наличие {client.model} через ollama list")
        run_id = config(client.version, client.settings).split("/")[-1]
        directory = out / (source_id[:16]+"-"+run_id)
        directory.mkdir(exist_ok=True)
        print("Результаты", directory, flush=True)
        with closing(sqlite3.connect(directory/"lock.sqlite", timeout=1)) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            with (directory/"run.log").open("a", encoding="utf-8") as log:
                with redirect_stdout(Tee(sys.stdout, log)), redirect_stderr(Tee(sys.stderr, log)):
                    print(datetime.now(timezone.utc).isoformat(), client.version, sc.PROMPT_VERSION)
                    try:
                        batch(directory, baseline, source_hash, source_id, client)
                    except Exception as exc:
                        print("Прогон прерван.", exc, file=log)
                        raise
        return directory


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Остановлено. Для продолжения повтори команду с теми же данными.")
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, zipfile.BadZipFile) as exc:
        sys.exit(f"Ошибка — {exc}")
