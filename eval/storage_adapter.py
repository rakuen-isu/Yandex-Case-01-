
import json

from score_cards import (
    RUBRIC_VERSION,
    PROMPT_VERSION,
    encode,
    digest,
    assemble,
    check_shape,
    PLAN_SCHEMA,
)


def load_jobs(db):
    rows = db.execute("""
        SELECT
            p.pair_id,
            s.id,
            s.query,
            s.platform,
            s.city,
            s.source_url,
            s.round_date,
            sc.operation,
            sc.object,
            sc.constraints_json,
            c.source_rank,
            c.name,
            c.profile_url,
            c.raw_text,
            (
                SELECT l.at
                FROM log l
                WHERE l.snapshot_id = s.id
                  AND l.stage = 'parse'
                  AND l.status = 'ok'
                ORDER BY l.at DESC, l.id DESC
                LIMIT 1
            ) AS parsed_at
        FROM pair p
        JOIN snapshot s
            ON s.id = p.snapshot_id
        JOIN scenario sc
            ON sc.query = s.query
        JOIN card c
            ON c.snapshot_id = p.snapshot_id
           AND c.source_rank = p.source_rank
        WHERE s.status = 'ok'
          AND c.is_ad = 0
        ORDER BY s.id, c.source_rank
    """).fetchall()

    jobs = []

    with db:
        for row in rows:
            (
                pair_id, sid, query, platform,
                city, source_url, round_date,
                operation, obj, constraints_json,
                source_rank, name, profile_url,
                raw_text, parsed_at
            ) = row

            if not parsed_at:
                raise ValueError(
                    f"Отсутствует parsed_at: {pair_id}"
                )

            constraints = [
                {
                    "type": item["key"],
                    "value": item["value"],
                }
                for item in json.loads(constraints_json)
            ]

            plan = {
                "operation": operation,
                "object": obj,
                "constraints": constraints,
            }

            check_shape(plan, PLAN_SCHEMA)

            keys = [item["type"] for item in constraints]

            if len(keys) != len(set(keys)):
                raise ValueError(
                    f"Повторяющийся тип ограничения: {pair_id}"
                )

            context = {
                "platform": platform,
                "city": city,
                "source_url": source_url,
                "parsed_at": parsed_at,
            }

            source = {
                **context,
                "round_date": round_date,
                "query": query,
                "snapshot_id": sid,
                "status": "ok",
            }

            record_id = digest(source)

            db.execute("""
                INSERT INTO source_record (
                    record_id,
                    snapshot_id,
                    query,
                    source_url,
                    parsed_at,
                    status,
                    raw_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(record_id) DO NOTHING
            """, (
                record_id,
                sid,
                query,
                source_url,
                parsed_at,
                "ok",
                encode(source),
            ))

            pair = {
                "pair_id": pair_id,
                "query": query,
                **plan,
                "card": {
                    "source_rank": source_rank,
                    "name": name,
                    "profile_url": profile_url,
                    "raw_text": raw_text,
                },
                "context": context,
            }

            jobs.append((record_id, sid, pair))

    return jobs


def save_annotation(db, client, pair, result, attempt, raw):
    pair_id = pair["pair_id"]

    operation = {
        "operation_score": result["operation_score"],
        "operation_reason": result["operation_reason"],
        "operation_evidence": result["operation_evidence"],
    }

    validated = assemble(
        pair,
        operation,
        result["constraints"],
    )

    if validated != result:
        raise ValueError(
            f"Некорректный результат: {pair_id}"
        )

    exists = db.execute("""
        SELECT 1
        FROM pair p
        JOIN card c
            ON c.snapshot_id = p.snapshot_id
           AND c.source_rank = p.source_rank
        JOIN snapshot s
            ON s.id = p.snapshot_id
        WHERE p.pair_id = ?
          AND c.is_ad = 0
          AND s.status = 'ok'
    """, (pair_id,)).fetchone()

    if not exists:
        raise ValueError(
            f"Недопустимая пара: {pair_id}"
        )

    run = digest([
        PROMPT_VERSION,
        RUBRIC_VERSION,
        client.version,
        client.settings,
    ])[:16]

    annotator_id = f"ollama:{client.model}/{run}"

    identity = (
        pair_id,
        annotator_id,
        RUBRIC_VERSION,
        client.version,
        PROMPT_VERSION,
    )

    status = (
        "valid" if attempt == 1
        else "retried_valid"
    )

    values = (
        str(result["operation_score"]),
        encode(result["operation_evidence"]),
        result["operation_reason"],
        result["full_match"],
        raw,
        status,
    )

    constraints = sorted([
        (
            item["type"],
            item["value"],
            item["result"],
            encode(item["evidence"]),
            item["reason"],
        )
        for item in result["constraints"]
    ])

    existing = db.execute("""
        SELECT
            id,
            operation_score,
            operation_evidence,
            operation_reason,
            full_match,
            raw_output,
            validation_status
        FROM annotation
        WHERE pair_id = ?
          AND annotator_id = ?
          AND rubric_version = ?
          AND model_version = ?
          AND prompt_version = ?
    """, identity).fetchone()

    if existing is not None:
        old_constraints = db.execute("""
            SELECT
                constraint_key,
                expected_value,
                result,
                evidence,
                reason
            FROM annotation_constraint
            WHERE annotation_id = ?
            ORDER BY constraint_key
        """, (existing[0],)).fetchall()

        if (
            tuple(existing[1:]) != values
            or [tuple(r) for r in old_constraints]
                != constraints
        ):
            raise ValueError(
                f"Конфликт оценки Qwen: {pair_id}"
            )

        return "skipped"

    cursor = db.execute("""
        INSERT INTO annotation (
            pair_id,
            annotator_id,
            rubric_version,
            model_version,
            prompt_version,
            annotator_kind,
            operation_score,
            operation_evidence,
            operation_reason,
            full_match,
            raw_output,
            validation_status
        )
        VALUES (?, ?, ?, ?, ?, 'llm', ?, ?, ?, ?, ?, ?)
    """, (*identity, *values))

    annotation_id = cursor.lastrowid

    db.executemany("""
        INSERT INTO annotation_constraint (
            annotation_id,
            constraint_key,
            expected_value,
            result,
            evidence,
            reason
        )
        VALUES (?, ?, ?, ?, ?, ?)
    """, [
        (annotation_id, *item)
        for item in constraints
    ])

    return "inserted"
