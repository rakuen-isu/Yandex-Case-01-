"""Добавить Qwen и Big Data в HTML-витрину первого среза."""
import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from html import escape
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1] / "data/first_slice/SPb_first_slice.html"

OPERATIONS = {
    "one_date": "Одна дата",
    "whole_archive": "Весь архив",
    "incremental_add": "Добавление партии",
    "full_rebuild": "Полный пересчёт",
    "one_batch": "Одна партия",
    "reparse_one_date": "C++: разбор исходных HTML за одну дату",
    "parse_replay-full": "C++: полные выдачи",
    "parse_replay-short": "C++: короткие выдачи",
    "parse_replay-empty": "C++: пустые выдачи",
    "parse_experiment-d07": "C++: эксперимент D+7",
    "parse_experiment-d14": "C++: эксперимент D+14",
}


def table(headers, rows):
    head = "".join(f'<th scope="col">{escape(header)}</th>' for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(value))}</td>" for value in row) + "</tr>"
        for row in rows
    )
    return (
        f'<div class="demo-scroll"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def score_section(db, model):
    total = db.execute("SELECT COUNT(*) FROM pair").fetchone()[0]
    scores = db.execute("""
        SELECT s.query, p.source_rank, c.name, a.operation_score, a.full_match,
               (SELECT group_concat(constraint_key || ' = ' || result, ', ')
                FROM (SELECT constraint_key, result FROM annotation_constraint
                      WHERE annotation_id = a.id ORDER BY constraint_key)),
               a.model_version, a.prompt_version, a.annotator_id, a.pair_id
        FROM annotation a
        JOIN pair p USING (pair_id)
        JOIN snapshot s ON s.id = p.snapshot_id
        JOIN card c ON c.snapshot_id = p.snapshot_id AND c.source_rank = p.source_rank
        WHERE a.annotator_kind = 'llm'
          AND a.validation_status IN ('valid', 'retried_valid')
          AND (a.model_version = ? OR substr(a.model_version, 1, length(?) + 1) = ? || '@')
        ORDER BY a.model_version, a.prompt_version, a.annotator_id, s.query, p.source_rank
    """, (model, model, model)).fetchall()
    scored = len({row[-1] for row in scores})
    text = (f"<h2>Оценка карточек · {escape(model)}</h2>"
            f"<p>Подготовлено пар: {total}. Пар с валидной оценкой: {scored}/{total}.</p>")
    if not scores:
        return text + "<p>В выбранной SQLite пока нет результатов модели.</p>"
    summary = Counter((row[6], row[7], row[8], row[4]) for row in scores)
    text += table(("Версия модели", "Промпт", "Прогон", "Решение", "Пар"),
                  [(*key, count) for key, count in sorted(summary.items())])
    return text + table(("Сценарий", "Ранг", "Исполнитель", "Операция", "Соответствие", "Условия",
                         "Версия модели", "Промпт", "Прогон", "ID пары"),
                        [(*row[:5], row[5] or "—", *row[6:]) for row in scores])


def decimal(value, pattern):
    return "—" if value is None else format(value, pattern)


def analytics_section(db, benchmark):
    text = "<h2>Big Data · выдача Яндекса</h2>"
    sections = (
        ("snapshot", False, "Исторические и сетевые снимки"),
        ("replay", False, "Тестовые реплеи"),
        ("replay", True, "Тестовый эксперимент с недельными интервалами"),
    )
    for provenance, modeled, title in sections:
        rows = db.execute("""
            SELECT s.batch_id, round_date, n_scenarios, n_available, n_ok, n_empty_organic,
                   n_short_top5, n_unavailable, n_download_error, n_parse_error,
                   organic_cards_cnt, ads_cards_cnt, mean_organic, repeated_slots, availability,
                   e.experiment_date, e.offset_days
            FROM serp_batch_summary AS s LEFT JOIN serp_experiment AS e USING (batch_id)
            WHERE provenance = ? AND (e.batch_id IS NOT NULL) = ?
            ORDER BY e.experiment_date, round_date, s.batch_id
        """, (provenance, modeled)).fetchall()
        if not rows:
            continue
        text += f"<h3>{title}</h3>"
        date_headers = ("Дата запуска UTC", "Условная дата", "Интервал, дни") if modeled else ("Дата",)
        display_rows = []
        for row in rows:
            (
                batch_id, round_date, *counts, mean_organic, repeated_slots,
                availability, experiment_date, offset_days,
            ) = row
            dates = (round_date, experiment_date, f"+{offset_days}") if modeled else (round_date,)
            display_rows.append((
                batch_id, *dates, *counts, decimal(mean_organic, ".2f"),
                repeated_slots, decimal(availability, ".1%"),
            ))
        text += table(("Партия", *date_headers, "Наблюдений", "Доступно", "Статус ok", "Без органики",
                       "Коротких", "Недоступно", "Ошибок загрузки", "Ошибок разбора",
                       "Органика", "Реклама", "Средний топ‑5", "Повторных позиций", "Доступность"),
                      display_rows)
        overlaps = db.execute("""
            SELECT j.batch_a, j.batch_b, j.query, j.common_profiles, j.total_profiles, j.jaccard
            FROM serp_jaccard AS j LEFT JOIN serp_experiment AS e ON e.batch_id = j.batch_a
            WHERE provenance = ? AND (e.batch_id IS NOT NULL) = ?
            ORDER BY j.batch_a, j.batch_b, j.query
        """, (provenance, modeled)).fetchall()
        if overlaps:
            jaccard_values = [row[-1] for row in overlaps if row[-1] is not None]
            average = sum(jaccard_values) / len(jaccard_values) if jaccard_values else None
            text += (f"<details><summary>Жаккар · {len(jaccard_values)} значений · "
                     f"среднее {decimal(average, '.3f')}</summary>")
            text += table(("Партия A", "Партия B", "Запрос", "Пересечение", "Объединение", "Жаккар"),
                          [(*r[:-1], decimal(r[-1], ".3f")) for r in overlaps])
            text += "</details>"
    if benchmark:
        data = json.loads(benchmark.read_text(encoding="utf-8"))
        origins = {"snapshot": "Реальные данные", "replay": "Тестовый реплей",
                   "experiment": "Тестовый эксперимент"}
        text += "<h3>Время и пиковая память</h3>"
        text += table(("Операция", "Происхождение", "Наблюдений", "Секунды", "RSS, МиБ"),
                      [(OPERATIONS[r["name"]], origins[r["provenance"]], r["observations"],
                        f'{r["elapsed_sec"]:.3f}', f'{r["peak_rss_mib"]:.1f}')
                       for r in data["measurements"]])
        text += f"<p>Даты архива в замерах: {escape(', '.join(data['snapshot_dates']))}.</p>"
    return text


def readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def render(scores, analytics, benchmark, output, model="qwen3:8b"):
    output_path = output.resolve()
    if output_path == TEMPLATE.resolve():
        raise ValueError("Укажите отдельный выходной HTML для демо")
    for input_path in (scores, analytics):
        if output_path == input_path.resolve() or (
            output_path.exists() and input_path.exists() and output_path.samefile(input_path)
        ):
            raise ValueError("--out не должен совпадать с --db или --analytics")
    html = TEMPLATE.read_text(encoding="utf-8")
    html = html.replace("Соответствие услуг запросу ещё не оценивали.",
                        'Оценки карточек и покрытие показаны <a href="#demo">в отчёте ниже</a>.', 1)
    start = html.index("<h2>")
    style = ("<style>.demo-scroll{overflow:auto}#demo table{border-collapse:collapse;width:100%;"
             "background:white;font-size:.88rem}#demo th,#demo td{padding:.45rem;"
             "border-bottom:1px solid #dfeaf1;text-align:left}#demo td{min-width:4rem}</style>")
    with readonly(scores) as score_db, readonly(analytics) as analytics_db:
        sections = score_section(score_db, model) + analytics_section(analytics_db, benchmark)
    output.write_text(html[:start] + style + '<section id="demo">' + sections + "</section>" + html[start:],
                      encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--analytics", required=True, type=Path)
    parser.add_argument("--benchmark", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    render(args.db, args.analytics, args.benchmark, args.out)


if __name__ == "__main__":
    main()
