
import argparse
import sqlite3
import sys

from pathlib import Path
from contextlib import closing

from score_cards import Ollama, score_pair
from storage_adapter import load_jobs, save_annotation


def main():
    parser = argparse.ArgumentParser(
        description="Оценка пар из общей SQLite через Qwen"
    )

    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--host", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="qwen3:8b")
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--max-tokens", type=int, default=192)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()

    if not args.db.is_file():
        parser.error("База данных не найдена")

    if args.timeout <= 0 or args.max_tokens <= 0:
        parser.error("timeout и max-tokens должны быть положительными")

    if args.limit is not None and args.limit <= 0:
        parser.error("limit должен быть положительным")

    if args.dry_run:
        uri = args.db.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=15)) as db:
            jobs = load_jobs(db, register_sources=False)
        print(f"Пар для оценки: {len(jobs[:args.limit])}")
        print("Проверка загрузки завершена. Модель не вызывается.")
        return 0

    schema = Path(__file__).with_name("schema.sql")

    with closing(sqlite3.connect(args.db, timeout=15)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(schema.read_text(encoding="utf-8"))

        jobs = load_jobs(db)

        if args.limit is not None:
            jobs = jobs[:args.limit]

        print(f"Пар для оценки: {len(jobs)}")

        if not jobs:
            return 0

        client = Ollama(args)

        completed = 0
        failed = 0

        for index, (record_id, sid, pair) in enumerate(jobs, 1):
            try:
                result, attempt = score_pair(
                    db,
                    client,
                    pair,
                    record_id,
                    sid,
                    1,
                    annotation_writer=save_annotation,
                )

                completed += 1

                print(
                    f"[{index}/{len(jobs)}] "
                    f"{pair['pair_id']}: "
                    f"{result['operation_score']}, "
                    f"{result['full_match']}"
                )

            except (ValueError, TimeoutError) as exc:
                failed += 1
                print(
                    f"Ошибка {pair['pair_id']}: {exc}",
                    file=sys.stderr,
                )

            except ConnectionError as exc:
                print(
                    f"Ошибка подключения к Ollama: {exc}",
                    file=sys.stderr,
                )
                break

        print(f"Успешно оценено: {completed}")
        print(f"Ошибок оценки: {failed}")
        print(f"Без результата: {len(jobs) - completed}")

        return int(completed != len(jobs))


if __name__ == "__main__":
    sys.exit(main())
