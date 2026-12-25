
import argparse
import hashlib
import json
import sqlite3

from collections import Counter
from pathlib import Path
from statistics import mean

from url_utils import normalize_url


ROOT = Path(__file__).resolve().parents[1]
AVAILABLE = {"ok", "empty"}
VALID = {"valid", "retried_valid"}


def average(values):
    values = [v for v in values if v is not None]
    return mean(values) if values else None


def bounds(exact, unknown):
    return {
        "lower": exact / 5,
        "upper": (exact + unknown) / 5,
        "hit": int(exact > 0),
        "hit_upper": int(exact + unknown > 0)
    }


def select_identity(db, annotator_id=None):
    rows = db.execute("""
        SELECT DISTINCT
            annotator_id,
            rubric_version,
            model_version,
            prompt_version
        FROM annotation
        WHERE annotator_kind = 'llm'
    """).fetchall()

    if annotator_id:
        rows = [
            r for r in rows
            if r["annotator_id"] == annotator_id
        ]

    if len(rows) != 1:
        raise ValueError(
            "Необходимо выбрать один запуск Qwen: "
            + str([dict(r) for r in rows])
        )

    return dict(rows[0])


def score_metadata(db, identity):
    # В одной базе могут быть попытки разных запусков одной модели.
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='llm_attempt'"
    ).fetchone():
        return {}

    name, _, run = identity["annotator_id"].rpartition("/")
    attempts = db.execute("""
        SELECT DISTINCT settings_json FROM llm_attempt
        WHERE stage = 'score' AND annotator_id = ?
          AND model_version = ? AND rubric_version = ? AND prompt_version = ?
          AND validation_status IN ('valid', 'retried_valid')
    """, (name, identity["model_version"], identity["rubric_version"],
          "score-" + identity["prompt_version"]))

    for (raw,) in attempts:
        settings = json.loads(raw)
        # Тот же идентификатор, что в eval/storage_adapter.py.
        key = [identity["prompt_version"], identity["rubric_version"],
               identity["model_version"], settings]
        canonical = json.dumps(key, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        if hashlib.sha256(canonical.encode()).hexdigest()[:16] == run:
            return {k: settings[k] for k in ("postprocess", "archive_sha256") if k in settings}
    return {}


def load_snapshots(db, date, identity):
    snapshots = db.execute("""
        SELECT
            s.id,
            s.query,
            s.platform,
            s.status,
            s.city,
            s.category,
            s.source_url,
            sc.query_type
        FROM snapshot s
        JOIN scenario sc ON sc.query = s.query
        WHERE s.round_date = ?
        ORDER BY s.platform, s.query
    """, (date,)).fetchall()

    if not snapshots:
        raise ValueError(f"Нет снимков за {date}")

    result = []
    seen = set()

    for snapshot in snapshots:
        item = dict(snapshot)
        sid = item["id"]

        key = (item["platform"], item["query"])

        if key in seen:
            raise ValueError(f"Повторный снимок: {key}")

        seen.add(key)

        cards = db.execute("""
            SELECT
                c.organic_rank,
                c.profile_url_norm,
                p.pair_id,
                a.operation_score,
                a.full_match,
                a.validation_status
            FROM card c
            LEFT JOIN pair p
                ON p.snapshot_id = c.snapshot_id
                AND p.source_rank = c.source_rank
            LEFT JOIN annotation a
                ON a.pair_id = p.pair_id
                AND a.annotator_kind = 'llm'
                AND a.annotator_id = ?
                AND a.rubric_version = ?
                AND a.model_version = ?
                AND a.prompt_version = ?
            WHERE c.snapshot_id = ?
              AND c.is_ad = 0
            ORDER BY c.organic_rank
        """, (
            identity["annotator_id"],
            identity["rubric_version"],
            identity["model_version"],
            identity["prompt_version"],
            sid
        )).fetchall()

        ads = db.execute("""
            SELECT COUNT(*)
            FROM card
            WHERE snapshot_id = ?
              AND is_ad = 1
        """, (sid,)).fetchone()[0]

        item["organic_count"] = len(cards)
        item["ads_count"] = ads
        item["available"] = item["status"] in AVAILABLE

        item["urls"] = sorted({
            c["profile_url_norm"] for c in cards
        })

        operations = Counter()
        full_matches = Counter()
        missing = 0

        ranks = [c["organic_rank"] for c in cards]

        if ranks != list(range(1, len(cards) + 1)):
            raise ValueError(f"Некорректные ранги: {sid}")

        if len(cards) > 5:
            raise ValueError(f"Больше пяти карточек: {sid}")

        for card in cards:
            if card["validation_status"] not in VALID:
                missing += 1
                continue

            operation = card["operation_score"]
            full_match = card["full_match"]

            if operation not in {"0", "1", "2", "unknown"}:
                raise ValueError(f"Неверная оценка: {sid}")

            if full_match not in {
                "exact", "not_exact", "unknown"
            }:
                raise ValueError(f"Неверный full_match: {sid}")

            operations[operation] += 1
            full_matches[full_match] += 1

        item["operation_counts"] = {
            k: operations[k]
            for k in ("0", "1", "2", "unknown")
        }

        item["full_match_counts"] = {
            k: full_matches[k]
            for k in ("exact", "not_exact", "unknown")
        }

        item["missing_annotations"] = missing

        item["operation"] = None
        item["full_match"] = None

        if item["available"] and missing == 0:
            item["operation"] = bounds(
                operations["2"],
                operations["unknown"]
            )

            item["full_match"] = bounds(
                full_matches["exact"],
                full_matches["unknown"]
            )

        result.append(item)

    return result


def summarize(rows):
    available = [r for r in rows if r["available"]]
    scored = [r for r in available if r["operation"] is not None]

    result = {
        "snapshots": len(rows),
        "available": len(available),
        "availability": len(available) / len(rows),
        "statuses": dict(Counter(r["status"] for r in rows)),
        "organic_cards": sum(r["organic_count"] for r in rows),
        "ads_cards": sum(r["ads_count"] for r in rows),
        "short_top5": sum(
            r["organic_count"] < 5 for r in available
        ),
        "scored_snapshots": len(scored),
        "missing_annotations": sum(
            r["missing_annotations"] for r in rows
        )
    }

    for metric in ("operation", "full_match"):
        result[metric] = {
            key: average(r[metric][key] for r in scored)
            for key in ("lower", "upper", "hit", "hit_upper")
        }

    return result


def common_metrics(rows):
    queries = {}
    for row in rows:
        available = queries.setdefault(row["platform"], set())
        if row["available"] and row["operation"] is not None and row["full_match"] is not None:
            available.add(row["query"])

    common = set.intersection(*queries.values()) if queries else set()
    if not common:
        return [], {}

    return sorted(common), {
        platform: summarize([
            row for row in rows
            if row["platform"] == platform and row["query"] in common
        ])
        for platform in sorted(queries)
    }


def calculate_jaccard(rows, repeat_root, repeat_date):
    index = {
        (r["platform"], r["query"]): r
        for r in rows
    }

    platforms = {
        "yandex": "Яндекс Исполнители",
        "2gis": "2ГИС"
    }

    result = {}

    for slug, platform in platforms.items():
        path = (
            repeat_root / "snapshots"
            / slug / repeat_date / "result.json"
        )

        records = json.loads(path.read_text(encoding="utf-8"))
        comparisons = []

        for query, record in sorted(records.items()):
            first = index.get((platform, query))

            if first is None:
                raise ValueError(f"Нет первого снимка: {query}")

            if (
                first["city"] != record["city"]
                or first["source_url"] != record["source_url"]
            ):
                raise ValueError(
                    f"Различаются условия снимков: {query}"
                )

            item = {
                "query": query,
                "first_status": first["status"],
                "repeat_status": record["status"],
                "intersection": None,
                "union": None,
                "jaccard": None
            }

            if (
                first["available"]
                and record["status"] in AVAILABLE
            ):
                a = set(first["urls"])
                b = {
                    normalize_url(c["profile_url"])
                    for c in record["top5"]
                }

                intersection = len(a & b)
                union = len(a | b)

                item["intersection"] = intersection
                item["union"] = union

                if union:
                    item["jaccard"] = intersection / union

            comparisons.append(item)

        values = [
            r["jaccard"] for r in comparisons
            if r["jaccard"] is not None
        ]

        result[platform] = {
            "mean": average(values),
            "comparable": len(values),
            "total": len(comparisons),
            "repeat_statuses": dict(Counter(
                r["status"] for r in records.values()
            )),
            "repeat_availability": sum(
                r["status"] in AVAILABLE
                for r in records.values()
            ) / len(records),
            "scenarios": comparisons
        }

    return result


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--date", default="2026-12-20")
    parser.add_argument("--repeat-date", default="2026-12-21")
    parser.add_argument("--annotator-id")
    parser.add_argument(
        "--repeat-root",
        type=Path,
        default=ROOT / "data/repeat_slice"
    )

    args = parser.parse_args()

    db = sqlite3.connect(
        args.db.resolve().as_uri() + "?mode=ro",
        uri=True
    )

    db.row_factory = sqlite3.Row

    try:
        identity = select_identity(db, args.annotator_id)
        rows = load_snapshots(db, args.date, identity)

        platforms = sorted({r["platform"] for r in rows})

        by_platform = {
            platform: summarize([
                r for r in rows
                if r["platform"] == platform
            ])
            for platform in platforms
        }

        by_query_type = {
            platform: {
                query_type: summarize([
                    r for r in rows
                    if r["platform"] == platform
                    and r["query_type"] == query_type
                ])
                for query_type in sorted({
                    r["query_type"] for r in rows
                    if r["platform"] == platform
                })
            }
            for platform in platforms
        }

        jaccard = calculate_jaccard(
            rows, args.repeat_root, args.repeat_date
        )

        common, paired = common_metrics(rows)
        report = {
            "date": args.date,
            "repeat_date": args.repeat_date,
            "annotation_identity": identity,
            "annotation_source": "llm",
            **score_metadata(db, identity),
            "common_queries": common,
            "by_platform_common": paired,
            "repeat_source": "saved_result_json",
            "denominator": 5,
            "overall": summarize(rows),
            "by_platform": by_platform,
            "by_query_type": by_query_type,
            "jaccard": jaccard,
            "scenarios": rows
        }

        args.output.parent.mkdir(
            parents=True, exist_ok=True
        )

        with args.output.open("x", encoding="utf-8") as out:
            json.dump(
                report, out,
                ensure_ascii=False,
                indent=2
            )
            out.write("\n")

        for platform, metrics in by_platform.items():
            print(f"\n=== {platform} ===")
            print(json.dumps(
                metrics, ensure_ascii=False, indent=2
            ))
            print("Jaccard:", jaccard[platform]["mean"])

        print("\nОтчёт:", args.output)

    finally:
        db.close()


if __name__ == "__main__":
    main()
