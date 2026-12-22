"""Пересчитать первый срез из исходных ответов Qwen. HTTP и генерации нет."""
import argparse
import json
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

import evidence
import first_slice
import run_batch as batch
import score_cards as sc
from run_batch import require


class Archive:
    def __init__(self, report):
        self.version = report["model"]
        self.model = self.version.split("@", 1)[0]
        self.settings = {**report["settings"], "postprocess": evidence.VERSION,
                         "archive_sha256": report["scored_sha256"]}
        self.origin = {"mode": "stored_qwen_outputs", "generated_utc": report["finished_utc"],
                       "new_model_requests": 0, "source_scored_sha256": report["scored_sha256"]}

    def request(self, *_):
        raise ValueError("Исходный ответ отсутствует или параметры запроса изменились.")


def import_attempts(db, source, client):
    """Переносим только проверенные ответы по операциям и условиям, без старых итогов."""
    source.row_factory = sqlite3.Row
    columns = [r[1] for r in db.execute("PRAGMA table_info(llm_attempt)")]
    insert = "INSERT INTO llm_attempt VALUES (" + ",".join("?" for _ in columns) + ")"
    queries = source.execute("""SELECT * FROM llm_attempt WHERE stage IN ('operation','constraint')
                                AND validation_status='valid' AND model_version=? AND rubric_version=?""",
                             (client.version, sc.RUBRIC_VERSION))
    with db:
        for r in queries:
            stage = r["stage"]
            data = json.loads(r["input_json"])
            settings = sc.stage_settings(client, stage)
            if (r["prompt_version"] != stage + "-" + sc.PROMPT_VERSION or
                    json.loads(r["settings_json"]) != settings):
                continue
            schema = sc.task_schema(stage, data["fragments"])
            expected = sc.digest([sc.PROMPT_VERSION, sc.RUBRIC_VERSION, client.version, settings,
                                  stage, r["record_id"], r["pair_id"], data, schema])
            require(expected == r["cache_key"], "Изменился вход " + r["pair_id"])
            reply = json.loads(r["raw_output"])
            sc.check_shape(reply, schema)
            require(sc.interpret(stage, data, reply) == json.loads(r["result_json"]),
                    "Ответ расходится с журналом " + r["pair_id"])
            db.execute(insert, tuple(r[k] for k in columns))
    counts = dict(db.execute("SELECT stage,count(*) FROM llm_attempt GROUP BY stage"))
    require(counts == {"operation": 235, "constraint": 135}, "Неполный журнал первого среза")


def rescore(archive, output, base):
    require(not output.exists(), f"Каталог уже существует. Выбери новый --out вместо {output}")
    batch.verify(archive)
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        temp = Path(temp)
        result = temp / "review"
        result.mkdir()
        original, seed = temp / "original.sqlite", temp / "input.sqlite"
        with zipfile.ZipFile(archive) as z:
            report = json.loads(z.read("report.json"))
            with z.open("data/project.sqlite") as src, original.open("wb") as dest:
                shutil.copyfileobj(src, dest)
        require(batch.checksum(original) == report["scored_sha256"], "Неверная копия БД")
        require("postprocess" not in report["settings"], "Нужен исходный прогон без новых правил")
        client = Archive(report)
        batch.snapshot(base, seed)
        with closing(sqlite3.connect(seed)) as db, first_slice.readonly(original) as old:
            old.execute("PRAGMA trusted_schema=OFF")
            for conn in (db, old):
                first_slice.check_slice(conn, batch.ROOT / "data/first_slice/pairs.jsonl")
            batch.tasks(db)
            require(not db.execute("SELECT 1 FROM llm_attempt").fetchone() and
                    not db.execute("SELECT 1 FROM annotation WHERE annotator_kind='llm'").fetchone(),
                    "Укажи --db без старых ответов Qwen")
            protected = batch.protected(db)
            import_attempts(db, old, client)
        batch.batch(result, seed, protected, batch.checksum(seed), client)
        first_slice.export_results(result / "project.sqlite", result)
        (result / "project.sqlite").unlink()  # Проверенная база уже внутри FOR_PASHA.zip.
        result.rename(output)
    print("Сохранённые ответы пересчитаны без генерации.", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=batch.ROOT / "data/project.sqlite")
    parser.add_argument("--archive", type=Path,
                        default=batch.ROOT / "archive_2026-12-20/Qwen235_with_gold.zip")
    parser.add_argument("--out", type=Path, default=batch.HERE / "runs" / evidence.VERSION)
    args = parser.parse_args()
    rescore(args.archive, args.out, args.db)
