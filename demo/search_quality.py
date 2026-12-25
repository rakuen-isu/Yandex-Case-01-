
"""Дашборд качества поисковой выдачи и разметки."""

import argparse
import json

from html import escape
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"
TEMPLATE = ROOT / "data/first_slice/SPb_first_slice.html"

TYPES = {
    "general_service": "Общая услуга",
    "specific_operation": "Конкретная операция",
    "object_or_brand": "Объект или бренд",
    "constrained": "С ограничениями"
}

METRICS = {
    "operation": "Операция",
    "constraints": "Ограничения",
    "full_match": "Полное соответствие"
}

ERRORS = {
    "operation_mismatch": "Ошибка оценки операции",
    "operation_1_to_2": "Завышение операции: 1 → 2",
    "unknown_to_2": "Завышение операции: unknown → 2",
    "full_match_mismatch": "Ошибка полного соответствия",
    "constraint_mismatch": "Ошибка ограничения",
    "false_exact": "Ложное полное соответствие",
    "constraint_no_to_yes": "Ограничение no → yes",
    "missing_valid_answer": "Нет валидного ответа"
}

COLORS = {
    "Яндекс Исполнители": "#3679b5",
    "2ГИС": "#c48a38"
}

STYLE = """
<style>
#search-quality {
    margin: 24px 0;
    font-variant-numeric: tabular-nums;
}
#search-quality .sq-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 12px;
    margin: 16px 0;
}
#search-quality .sq-paired {
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 330px), 1fr));
}
#search-quality .sq-paired h3 {
    margin: 0 0 14px;
}
#search-quality .sq-paired .sq-bar {
    display: flex;
    height: 12px;
}
#search-quality .sq-paired .sq-label {
    margin-bottom: 16px;
    font-size: 14px;
}
#search-quality .sq-paired strong {
    color: #006458;
    font-size: 21px;
}
#search-quality .sq-paired .sq-unknown {
    background: repeating-linear-gradient(120deg, #f8deac 0 4px, #eac57c 4px 7px);
}
#search-quality .sq-card {
    background: white;
    padding: 18px;
    border: 1px solid #dfeaf1;
    border-radius: 12px;
    min-width: 0;
}
#search-quality .sq-value {
    font-size: 30px;
    font-weight: 700;
    color: #172e44;
}
#search-quality .sq-label {
    color: #526a82;
    font-size: 13px;
}
#search-quality .sq-scroll {
    overflow-x: auto;
    margin: 12px 0;
}
#search-quality table {
    border-collapse: collapse;
    width: 100%;
    background: white;
    font-size: 14px;
}
#search-quality th,
#search-quality td {
    padding: 10px;
    border-bottom: 1px solid #dfeaf1;
    text-align: left;
}
#search-quality th {
    background: #e4edf3;
}
#search-quality tbody tr:hover {
    background: #f5f8fa;
}
#search-quality .sq-bar {
    height: 9px;
    background: #e4edf3;
    border-radius: 5px;
    margin: 5px 0 12px;
    overflow: hidden;
}
#search-quality .sq-fill {
    height: 100%;
    border-radius: 5px;
}
#search-quality .sq-note {
    background: white;
    border-left: 3px solid #7890a6;
    padding: 12px 16px;
    font-size: 14px;
}
#search-quality select {
    padding: 8px;
    border: 1px solid #bacbd8;
    border-radius: 6px;
    background: white;
    color: #172e44;
    margin: 5px;
}
#search-quality details {
    margin: 10px 0;
}
#search-quality tr[hidden] {
    display: none;
}
#search-quality nav {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    margin: 16px 0;
}
#search-quality nav a {
    background: white;
    border: 1px solid #dfeaf1;
    border-radius: 6px;
    padding: 6px 12px;
    text-decoration: none;
    font-size: 13px;
}
#search-quality h2 {
    margin-top: 30px;
}
#search-quality h3 {
    margin-top: 24px;
}
</style>
"""


def read_json(path):
    return json.loads(
        Path(path).read_text(encoding="utf-8")
    )


def esc(value):
    return escape(str(value), quote=True)


def pct(value):
    return "—" if value is None else f"{value:.2%}"


def decimal(value):
    return "—" if value is None else f"{value:.3f}"


def display(value):
    return "—" if value is None else str(value)


def table(headers, rows, table_id=None):
    attr = (
        f' id="{esc(table_id)}"'
        if table_id else ""
    )

    head = "".join(
        f'<th scope="col">{esc(h)}</th>'
        for h in headers
    )

    body = "".join(
        "<tr>" + "".join(
            f"<td>{esc(display(value))}</td>"
            for value in row
        ) + "</tr>"
        for row in rows
    )

    return (
        f'<div class="sq-scroll"><table{attr}>'
        f"<thead><tr>{head}</tr></thead>"
        f"<tbody>{body}</tbody></table></div>"
    )


def card(label, value):
    return (
        '<div class="sq-card">'
        f'<div class="sq-label">{esc(label)}</div>'
        f'<div class="sq-value">{esc(value)}</div>'
        "</div>"
    )


def bar(label, value, color):
    if value is None:
        return f"<p>{esc(label)}: —</p>"

    width = max(0, min(100, value * 100))

    return (
        f"<div>{esc(label)} — <b>{pct(value)}</b></div>"
        '<div class="sq-bar">'
        f'<div class="sq-fill" style="width:{width:.2f}%;'
        f'background:{color}"></div></div>'
    )


def interval(metric):
    if metric is None:
        return "—"

    return (
        f'{pct(metric["lower"])} — '
        f'{pct(metric["upper"])}'
    )


def navigation(with_experiment=False):
    links = (
        ("sq-overview", "Сводка"),
        ("sq-comparison", "Площадки"),
        ("sq-availability", "Доступность"),
        ("sq-jaccard", "Jaccard"),
        ("sq-scenario-section", "Сценарии"),
        ("sq-agreement", "Cohen’s κ"),
        ("sq-evaluation", "Qwen vs Gold"),
        ("sq-errors", "Ошибки"),
        ("sq-methodology", "Методология")
    )

    if with_experiment:
        links = links[:2] + (("sq-gis-ab", "Эксперимент 2ГИС"),) + links[2:]
    return "<nav>" + "".join(
        f'<a href="#{key}">{esc(label)}</a>'
        for key, label in links
    ) + "</nav>"


def overview(data):
    total = data["overall"]

    scenarios = len({
        row["query"] for row in data["scenarios"]
    })

    text = (
        '<h2 id="sq-overview">'
        "Качество поисковой выдачи</h2>"
    )

    text += (
        f'<p>Первый срез: {esc(data["date"])}. '
        f'Повторный срез: {esc(data["repeat_date"])}.</p>'
    )

    text += navigation(has_profile_experiment(data))
    text += '<div class="sq-grid">'

    for label, value in (
        ("Сценариев", scenarios),
        ("Площадок", len(data["by_platform"])),
        ("Органических карточек", total["organic_cards"]),
        ("Рекламных карточек", total["ads_cards"]),
        (
            "Доступных снимков",
            f'{total["available"]}/{total["snapshots"]}'
        ),
        ("Доступность", pct(total["availability"]))
    ):
        text += card(label, value)

    text += "</div>"

    identity = data["annotation_identity"]

    model = identity["model_version"].split("@")[0]
    stage = (f'после evidence.py ({esc(data["postprocess"])})'
             if data.get("postprocess") else "без подтверждённой постобработки")
    text += (
        f'<p class="sq-note"><strong>{esc(model)} {stage}.</strong> '
        'Оценки основаны на тексте карточек. Ручная проверка охватывает часть выборки.</p>'
        '<details><summary>Версии и источник оценок</summary>'
        f'<p>Модель {esc(identity["model_version"])}<br>'
        f'Промпт {esc(identity["prompt_version"])}<br>'
        f'Прогон {esc(identity["annotator_id"])}</p>'
    )
    if data.get("archive_sha256"):
        text += (f'<p>Пересчёт сохранённых ответов через rescore.py. '
                 f'SHA-256 исходной базы {esc(data["archive_sha256"])}</p>')
    text += "</details>"

    return text


def paired_comparison(data):
    common = set(data["common_queries"])
    if not common:
        return "<p>Нет общих запросов с полными оценками.</p>"

    text = (
        f'<p>Общих запросов с оценками на обеих площадках — <b>{len(common)}</b>. '
        'Зелёный цвет показывает подтверждённые совпадения. '
        'Полосатая часть добавляет карточки с недостатком данных до верхней границы.</p>'
        '<div class="sq-grid sq-paired">'
    )
    for platform, metrics in data["by_platform_common"].items():
        rows = [r for r in data["scenarios"]
                if r["platform"] == platform and r["query"] in common]
        total = len(rows) * data["denominator"]
        text += f'<div class="sq-card"><h3>{esc(platform)}</h3>'
        for key, label, match in (("operation", "Точная операция", "2"),
                                  ("full_match", "Полное совпадение", "exact")):
            metric = metrics[key]
            hits = sum(r[key + "_counts"][match] for r in rows)
            unknown = sum(r[key + "_counts"]["unknown"] for r in rows)
            text += (
                f'<div>{label} · <strong>{pct(metric["lower"])}</strong></div>'
                '<div class="sq-bar" aria-hidden="true">'
                f'<span style="background:#007666;width:{hits / total:.4%}"></span>'
                f'<span class="sq-unknown" style="width:{unknown / total:.4%}"></span></div>'
                f'<div class="sq-label">Подтверждено {hits} из {total} · '
                f'Неизвестно {unknown}<br>Верхняя граница {pct(metric["upper"])}</div>'
            )
        text += (f'<div>Хотя бы одно полное совпадение в топ-5 '
                 f'— <b>{pct(metrics["full_match"]["hit"])}</b> запросов</div></div>')
    text += "</div>"
    excluded = sorted({r["query"] for r in data["scenarios"]} - common)
    if excluded:
        text += ('<p class="sq-note">Из сравнения исключены запросы без полной оценки '
                 'хотя бы на одной площадке. В статистике доступности они сохранены. '
                 + esc(", ".join(excluded)) + '.</p>')
    return text


def comparison(data):
    text = (
        '<h3 id="sq-comparison">'
        "Сравнение площадок</h3>"
    )

    paired = "by_platform_common" in data
    if paired:
        text += paired_comparison(data)
        text += "<details><summary>Все снимки каждой площадки, включая необщие запросы</summary>"

    rows = []

    for platform, m in data["by_platform"].items():
        rows.append((
            platform,
            f'{m["available"]}/{m["snapshots"]}',
            m["organic_cards"],
            m["ads_cards"],
            interval(m["operation"]),
            interval(m["full_match"]),
            pct(m["operation"]["hit"]),
            pct(m["operation"]["hit_upper"]),
            pct(m["full_match"]["hit"]),
            pct(m["full_match"]["hit_upper"]),
            pct(m["availability"]),
            decimal(data["jaccard"][platform]["mean"])
        ))

    text += table((
        "Площадка",
        "Доступно",
        "Органика",
        "Реклама",
        "Операция: границы",
        "Full match: границы",
        "Hit@5 операции",
        "Hit@5 операции: верхняя",
        "Hit@5 full match",
        "Hit@5 full match: верхняя",
        "Доступность",
        "Jaccard"
    ), rows)

    text += '<div class="sq-grid">'

    for platform, m in data["by_platform"].items():
        color = COLORS.get(platform, "#7890a6")

        text += (
            '<div class="sq-card">'
            f"<h3>{esc(platform)}</h3>"
        )

        text += bar(
            "Точная операция",
            m["operation"]["lower"], color
        )

        text += bar(
            "Точная операция: верхняя граница",
            m["operation"]["upper"], color
        )

        text += bar(
            "Полное соответствие",
            m["full_match"]["lower"], color
        )

        text += bar(
            "Полное соответствие: верхняя граница",
            m["full_match"]["upper"], color
        )

        text += bar(
            "Хотя бы один полный match",
            m["full_match"]["hit"], color
        )

        text += bar(
            "Доступность", m["availability"], color
        )

        text += bar(
            "Jaccard",
            data["jaccard"][platform]["mean"],
            color
        )

        text += "</div>"

    return text + "</div>" + ("</details>" if paired else "")


def availability_section(data):
    rows = []

    for platform, m in data["by_platform"].items():
        rows.append((
            platform,
            m["snapshots"],
            m["statuses"].get("ok", 0),
            m["statuses"].get("empty", 0),
            m["statuses"].get("download_error", 0),
            m["statuses"].get("parse_error", 0),
            m["short_top5"],
            m["missing_annotations"],
            pct(m["availability"])
        ))

    return (
        '<h3 id="sq-availability">'
        "Доступность и ошибки</h3>"
        + table((
            "Площадка",
            "Всего",
            "OK",
            "Пустых",
            "Ошибок загрузки",
            "Ошибок разбора",
            "Коротких топ-5",
            "Нет оценок",
            "Доступность"
        ), rows)
    )


def query_types_section(data):
    rows = []

    for platform, types in data["by_query_type"].items():
        for query_type, m in types.items():
            rows.append((
                platform,
                TYPES.get(query_type, query_type),
                m["snapshots"],
                m["available"],
                interval(m["operation"]),
                interval(m["full_match"]),
                pct(m["full_match"]["hit"])
            ))

    return "<h3>Типы запросов по всем снимкам каждой площадки</h3>" + table((
        "Площадка",
        "Тип",
        "Снимков",
        "Доступно",
        "Операция",
        "Full match",
        "Hit@5 full match"
    ), rows)


def jaccard_section(data):
    text = (
        '<h3 id="sq-jaccard">'
        "Стабильность выдачи</h3>"
    )

    summary = []
    rows = []

    for platform, result in data["jaccard"].items():
        summary.append((
            platform,
            decimal(result["mean"]),
            f'{result["comparable"]}/{result["total"]}',
            pct(result["repeat_availability"])
        ))

        for item in result["scenarios"]:
            rows.append((
                platform,
                item["query"],
                item["first_status"],
                item["repeat_status"],
                item["intersection"],
                item["union"],
                decimal(item["jaccard"])
            ))

    text += table((
        "Площадка",
        "Средний Jaccard",
        "Сопоставимо",
        "Доступность повтора"
    ), summary)

    text += table((
        "Площадка",
        "Запрос",
        "Первый срез",
        "Повтор",
        "Пересечение",
        "Объединение",
        "Jaccard"
    ), rows)

    text += (
        '<p class="sq-note">'
        "Jaccard измеряет совпадение множеств "
        "нормализованных URL органических карточек. "
        "Порядок карточек не учитывается. "
        "Недоступные снимки исключены. "
        "Повторный срез прочитан из сохранённых JSON. "
        "Стабильность не равнозначна релевантности."
        "</p>"
    )

    return text


def scenarios_section(data):
    text = (
        '<h3 id="sq-scenario-section">'
        "Метрики отдельных сценариев</h3>"
    )

    text += (
        '<label>Площадка <select id="sq-platform">'
        '<option value="">Все площадки</option>'
    )

    for platform in sorted(data["by_platform"]):
        text += (
            f'<option value="{esc(platform)}">'
            f"{esc(platform)}</option>"
        )

    text += "</select></label>"

    text += (
        '<label>Тип запроса <select id="sq-type">'
        '<option value="">Все типы</option>'
    )

    for label in TYPES.values():
        text += (
            f'<option value="{esc(label)}">'
            f"{esc(label)}</option>"
        )

    text += "</select></label>"

    text += (
        '<label>Статус <select id="sq-status">'
        '<option value="">Все статусы</option>'
    )

    for status in sorted({
        item["status"] for item in data["scenarios"]
    }):
        text += (
            f'<option value="{esc(status)}">'
            f"{esc(status)}</option>"
        )

    text += "</select></label>"

    rows = []

    for item in data["scenarios"]:
        full = item["full_match"]

        rows.append((
            item["platform"],
            TYPES.get(item["query_type"], item["query_type"]),
            item["query"],
            item["status"],
            item["organic_count"],
            item["ads_count"],
            interval(item["operation"]),
            interval(full),
            pct(full["hit"]) if full else "—"
        ))

    text += '<p id="sq-visible-count"></p>'

    text += table((
        "Площадка",
        "Тип",
        "Запрос",
        "Статус",
        "Органика",
        "Реклама",
        "Операция",
        "Full match",
        "Hit@5"
    ), rows, "sq-scenarios")

    text += """
<script>
(function () {
    const platform = document.getElementById("sq-platform");
    const type = document.getElementById("sq-type");
    const status = document.getElementById("sq-status");
    const counter = document.getElementById("sq-visible-count");
    const rows = document.querySelectorAll(
        "#sq-scenarios tbody tr"
    );

    function filter() {
        let visible = 0;

        for (const row of rows) {
            row.hidden =
                (platform.value !== "" &&
                 row.cells[0].textContent !== platform.value)
                ||
                (type.value !== "" &&
                 row.cells[1].textContent !== type.value)
                ||
                (status.value !== "" &&
                 row.cells[3].textContent !== status.value);

            if (!row.hidden) {
                visible++;
            }
        }

        counter.textContent =
            "Показано: " + visible + " из " + rows.length;
    }

    platform.addEventListener("change", filter);
    type.addEventListener("change", filter);
    status.addEventListener("change", filter);

    filter();
})();
</script>
"""

    return text


def problematic_section(data):
    rows = []

    for item in data["scenarios"]:
        reasons = []

        if not item["available"]:
            reasons.append(item["status"])

        elif item["full_match"] is None:
            reasons.append("Нет полной разметки")

        else:
            if item["full_match"]["hit"] == 0:
                reasons.append(
                    "Нет подтверждённого full match"
                )

            if item["organic_count"] < 5:
                reasons.append("Неполный топ-5")

        if reasons:
            rows.append((
                item["platform"],
                item["query"],
                "; ".join(reasons),
                interval(item["full_match"])
            ))

    text = "<h3>Проблемные сценарии</h3>"

    text += table((
        "Площадка",
        "Запрос",
        "Проблема",
        "Границы full match"
    ), rows)

    unstable = []

    for platform, result in data["jaccard"].items():
        for item in result["scenarios"]:
            value = item["jaccard"]

            if value is not None and value < 0.5:
                unstable.append((
                    platform,
                    item["query"],
                    decimal(value)
                ))

    text += "<h3>Сценарии с Jaccard ниже 0,5</h3>"

    text += table((
        "Площадка",
        "Запрос",
        "Jaccard"
    ), unstable)

    return text


def matrix_section(matrix, actual, predicted):
    labels = list(matrix)

    rows = [
        (
            label,
            *(matrix[label].get(k, 0) for k in labels)
        )
        for label in labels
    ]

    return (
        f"<p>Строки: {esc(actual)}. "
        f"Столбцы: {esc(predicted)}.</p>"
        + table((actual, *labels), rows)
    )


def agreement_section(data):
    text = (
        '<h2 id="sq-agreement">'
        "Согласованность разметчиков</h2>"
    )

    text += '<div class="sq-grid">'

    for key, title in METRICS.items():
        text += card(
            f"Cohen’s κ · {title}",
            decimal(data[key]["cohen_kappa"])
        )

    text += "</div>"

    rows = []

    for key, title in METRICS.items():
        m = data[key]

        rows.append((
            title,
            m["n"],
            m["matches"],
            m["disagreements"],
            pct(m["observed_agreement"]),
            pct(m["expected_agreement"]),
            decimal(m["cohen_kappa"])
        ))

    text += table((
        "Метрика",
        "Оценок",
        "Совпадений",
        "Расхождений",
        "Согласие",
        "Случайное согласие",
        "Cohen’s κ"
    ), rows)

    text += "<details><summary>Матрицы согласия A/B</summary>"

    for key, title in METRICS.items():
        text += f"<h4>{esc(title)}</h4>"

        text += matrix_section(
            data[key]["confusion_matrix"],
            "Разметчик A",
            "Разметчик B"
        )

    text += "</details>"

    text += (
        '<p class="sq-note">'
        "Согласованность рассчитана до согласования Gold. "
        f'Карточек: {data["operation"]["n"]}. '
        f'Ограничений: {data["constraints"]["n"]}. '
        "Калибровочные карточки исключены. "
        "При калибровке и согласовании Gold "
        "использовалась помощь ИИ; отдельные оценки "
        "основной разметки также получили подсказки ИИ."
        "</p>"
    )

    return text


def evaluation_section(data, reviewed=False):
    stage = "после evidence.py" if reviewed else "исходный прогон"
    text = (
        '<h2 id="sq-evaluation">'
        f"Qwen vs Gold — {stage}</h2>"
    )

    text += (
        f'<p>Модель: {esc(data["model_version"])}. '
        f'Промпт: {esc(data["prompt_version"])}. '
        f'Прогон: {esc(data["llm_id"])}.</p>'
    )

    if reviewed:
        n = data["overall"]["full_match"]["total"]
        text += (f'<p class="sq-note">Правила evidence.py подбирали на этих же парах '
                 f'({n}). Согласие с Gold на них может быть выше, чем на новых данных.</p>')

    overall = data["overall"]

    text += '<div class="sq-grid">'

    for key, title in METRICS.items():
        m = overall.get(key)

        if m is not None:
            text += card(
                f"Accuracy · {title}",
                pct(m["accuracy"])
            )

    text += "</div>"

    rows = []

    groups = [
        ("Все площадки", overall),
        *data["by_platform"].items()
    ]

    for platform, metrics in groups:
        for key, title in METRICS.items():
            m = metrics.get(key)

            if m is None:
                continue

            rows.append((
                platform,
                title,
                m["total"],
                m["valid"],
                m["correct"],
                pct(m["coverage"]),
                pct(m["accuracy"]),
                decimal(m["macro_f1"]),
                pct(m["end_to_end_accuracy"])
            ))

    text += table((
        "Площадка",
        "Метрика",
        "Всего",
        "Валидных",
        "Верных",
        "Coverage",
        "Accuracy",
        "Macro-F1",
        "End-to-end"
    ), rows)

    text += '<div class="sq-grid">'

    for platform, metrics in data["by_platform"].items():
        color = COLORS.get(platform, "#7890a6")

        text += (
            '<div class="sq-card">'
            f"<h4>{esc(platform)}</h4>"
        )

        for key, title in METRICS.items():
            m = metrics.get(key)

            if m is not None:
                text += bar(
                    title,
                    m["accuracy"],
                    color
                )

        text += "</div>"

    text += "</div>"

    for platform, metrics in groups:
        text += (
            "<details>"
            f"<summary>Матрицы ошибок · "
            f"{esc(platform)}</summary>"
        )

        for key, title in METRICS.items():
            m = metrics.get(key)

            if m is None:
                continue

            text += f"<h4>{esc(title)}</h4>"

            text += matrix_section(
                m["confusion_matrix"],
                "Gold",
                "Qwen"
            )

        text += "</details>"

    text += (
        '<p class="sq-note">'
        "Accuracy характеризует совпадение оценок "
        "Qwen с Gold, а не качество поисковой площадки. "
        "Macro-F1 усредняется по классам, "
        "представленным в Gold. "
        "</p>"
    )

    return text


def errors_section(data, reviewed=False):
    stage = "после evidence.py" if reviewed else "в исходном прогоне"
    text = (
        '<h2 id="sq-errors">'
        f"Ошибки Qwen {stage}</h2>"
    )

    counts = data["overall"]["error_counts"]

    rows = [
        (ERRORS.get(key, key), count)
        for key, count in sorted(
            counts.items(),
            key=lambda item: (-item[1], item[0])
        )
    ]

    text += table(
        ("Тип ошибки", "Количество"),
        rows
    )

    text += (
        "<p>Одна карточка может содержать "
        "несколько типов ошибок.</p>"
    )

    rows = []

    for item in data["overall"]["errors"]:
        constraints = "; ".join(
            f'{c["key"]}: {c["gold"]} → {c["llm"]}'
            for c in item.get("constraint_errors", [])
        )

        rows.append((
            item["pair_id"],
            item["platform"],
            item["query"],
            item.get("name", "—"),
            (
                f'{item.get("gold_operation", "—")} → '
                f'{item.get("llm_operation", "—")}'
            ),
            (
                f'{item.get("gold_full_match", "—")} → '
                f'{item.get("llm_full_match", "—")}'
            ),
            constraints or "—"
        ))

    text += (
        "<details>"
        "<summary>Карточки с ошибками</summary>"
    )

    text += table((
        "ID",
        "Площадка",
        "Запрос",
        "Исполнитель",
        "Операция Gold → Qwen",
        "Full match Gold → Qwen",
        "Ограничения"
    ), rows)

    text += "</details>"

    return text


def methodology():
    return """
<h2 id="sq-methodology">Методология и ограничения</h2>

<div class="sq-note">

<p>
<b>Релевантность.</b>
Нижняя граница: E/5.
Верхняя граница: (E+U)/5.
E — число точных результатов,
U — число результатов с оценкой unknown.
</p>

<p>
<b>Full match.</b>
Используются классы exact и unknown.
Hit@5 показывает долю оценённых доступных сценариев,
в которых найден хотя бы один точный результат.
</p>

<p>
<b>Доступность.</b>
Недоступные снимки не считаются нерелевантными.
Реклама исключена из оценки качества.
Профи.ру не участвует в сравнении поисковых выдач.
</p>

<p>
<b>Стабильность.</b>
Jaccard рассчитывается по множествам нормализованных URL.
Недоступные снимки исключаются.
Интервал между реальными срезами — один день.
</p>

<p>
<b>Разметка.</b>
Gold сформирован после согласования оценок A и B.
Ручная контрольная выборка не покрывает все карточки.
Поисковые метрики рассчитаны по оценкам LLM.
</p>

<p>
<b>Ограничения.</b>
Оценки LLM могут содержать систематические ошибки.
Стабильность выдачи не равнозначна её качеству.
Результаты одного города, категории и периода
нельзя автоматически распространять на весь рынок.
</p>

<p>
<b>Версии модели.</b>
Исходный прогон и результаты последующей постобработки
необходимо анализировать отдельно.
Проверка постобработки на выборке, использованной
для её разработки, не является независимой оценкой.
</p>

</div>
"""


def validate_reports(search, agreement, evaluation):
    identity = search["annotation_identity"]

    if agreement["rubric_version"] != evaluation["rubric_version"]:
        raise ValueError(
            "Разные версии критериев в отчётах разметки"
        )

    if identity["rubric_version"] != evaluation["rubric_version"]:
        raise ValueError(
            "Разные версии критериев поисковых метрик и Gold"
        )

    fields = {
        "annotator_id": "llm_id",
        "model_version": "model_version",
        "prompt_version": "prompt_version"
    }

    for search_key, eval_key in fields.items():
        if identity[search_key] != evaluation[eval_key]:
            raise ValueError(
                f"Разные прогоны Qwen: {search_key}"
            )

    if agreement["operation"]["n"] != evaluation["overall"]["operation"]["total"]:
        raise ValueError(
            "Разный размер контрольной выборки"
        )

    if agreement["constraints"]["n"] != evaluation["overall"]["constraints"]["total"]:
        raise ValueError(
            "Разное количество контрольных ограничений"
        )


def has_profile_experiment(search):
    return (search["date"] == "2026-12-20"
            and search.get("postprocess") == "evidence-1.1"
            and search["annotation_identity"]["annotator_id"] == "ollama:qwen3:8b/5decc4f9e3d9dfa2")


def profile_experiment(search, experiment):
    """Проверяем парность и показываем эксперимент отдельно от основной выдачи."""
    identity = search["annotation_identity"]
    if (experiment["mode"] != "ollama" or experiment["model"] != identity["model_version"]
            or experiment["rules"] != search["postprocess"]
            or experiment["prompt"] != identity["prompt_version"]):
        raise ValueError("Версии оценки 2ГИС не совпадают")

    rows = experiment["rows"]
    snapshots = {r["query"]: r for r in search["scenarios"]
                 if r["platform"] == "2ГИС" and r["available"]}
    if len(rows) != 115 or len({r["id"] for r in rows}) != 115 or len(snapshots) != 23:
        raise ValueError("Нарушен состав пар 2ГИС")
    for query, source in snapshots.items():
        group = [r for r in rows if r["query"] == query]
        if len(group) != 5:
            raise ValueError("Нарушен топ-5 в эксперименте")
        for field in ("operation", "full_match"):
            key = "operation_score" if field == "operation" else field
            for value, n in source[field + "_counts"].items():
                if sum(str(r["A"][key]) == value for r in group) != n:
                    raise ValueError("Базовые оценки 2ГИС не совпадают")
    if any(r[s]["pair_id"] != r["id"] for r in rows for s in "AB"):
        raise ValueError("Нарушена привязка ответов к карточкам")
    added = [r for r in rows if r["extra"]]
    if len(added) != 24 or any(r["A"] != r["B"] for r in rows if not r["extra"]):
        raise ValueError("Изменились условия эксперимента 2ГИС")

    stats = {}
    for side in "AB":
        counts = {label: sum(r[side]["full_match"] == label for r in rows)
                  for label in ("exact", "not_exact", "unknown")}
        counts["operation_2"] = sum(r[side]["operation_score"] == 2 for r in rows)
        counts["hit"] = len({r["query"] for r in rows if r[side]["full_match"] == "exact"})
        if counts != experiment["stats"][side]:
            raise ValueError("Итоги эксперимента не совпадают с ответами Qwen")
        stats[side] = counts

    summary = []
    for key, label in (("operation_2", "Точная операция"), ("exact", "Полное совпадение"),
                       ("unknown", "Недостаточно данных"), ("not_exact", "Нет полного совпадения"),
                       ("hit", "Запросы с полным совпадением в топ-5")):
        total = len(snapshots) if key == "hit" else len(rows)
        a, b = stats["A"][key], stats["B"][key]
        summary.append((label, f"{a}/{total} · {pct(a/total)}", f"{b}/{total} · {pct(b/total)}",
                        f"{100 * (b-a)/total:+.2f} п. п."))

    text = (
        '<h2 id="sq-gis-ab">2ГИС · Что меняют сведения из профиля</h2>'
        '<p>Вариант A использует текст выдачи. В варианте B у 24 из 115 пар добавлены '
        'рубрики и признаки услуг из профилей филиалов в сохранённых HTML. '
        'Для 91 пары с тем же текстом ответ использован повторно. '
        'Порядок карточек и настройки Qwen одинаковы.</p>'
    )
    text += table(("Метрика", "A · Выдача", "B · С профилем", "Разница"), summary)
    text += (
        '<p class="sq-note"><strong>Три из четырёх новых полных совпадений</strong> '
        'относятся к запросу «Услуги сантехника». Четвёртое спорное. '
        'У «Дим-Сервиса» (29:5) ремонт стиральных машин и установка техники указаны '
        'раздельно. Подключение именно стиральной машины не подтверждено.</p>'
        '<p>В паре 34:6 общий выезд «Ленремонта» нельзя уверенно связать с сантехником. '
        'При дополнительной оценке ИИ пары 29:5 и 34:6 получили соответственно '
        'not_exact и unknown. Тогда остаётся 8 полных совпадений из 115 (6,96%). '
        'В таблице сохранены ответы Qwen. Независимой разметки расширенных карточек нет. '
        'Эксперимент показывает, как сведения влияют на оценку при неизменной выдаче.</p>'
        '<details><summary>Посмотреть 24 дополненные пары</summary>'
    )
    text += table(("ID", "Запрос", "Исполнитель", "Дополнительные сведения", "A → B"), [
        (r["id"], r["query"], r["name"], " · ".join(r["extra"]),
         r["A"]["full_match"] + " → " + r["B"]["full_match"]) for r in added
    ])
    return text + "</details>"


def search_quality_section(
    report_path=REPORTS / "search_metrics.json",
    agreement_path=REPORTS / "agreement.json",
    evaluation_path=REPORTS / "evaluation_reviewed.json"
):
    search = read_json(report_path)
    agreement = read_json(agreement_path)
    evaluation = read_json(evaluation_path)

    validate_reports(search, agreement, evaluation)
    reviewed = bool(search.get("postprocess"))
    experiment = ""
    if has_profile_experiment(search):
        experiment = profile_experiment(search, read_json(REPORTS / "2gis_ab.json"))

    return (
        STYLE
        + '<section id="search-quality">'
        + overview(search)
        + comparison(search)
        + experiment
        + availability_section(search)
        + query_types_section(search)
        + jaccard_section(search)
        + scenarios_section(search)
        + problematic_section(search)
        + agreement_section(agreement)
        + evaluation_section(evaluation, reviewed)
        + errors_section(evaluation, reviewed)
        + methodology()
        + "</section>"
    )


def render(
    template,
    report,
    output,
    agreement=REPORTS / "agreement.json",
    evaluation=REPORTS / "evaluation_reviewed.json"
):
    template = Path(template)
    output = Path(output)

    if template.resolve() == output.resolve():
        raise ValueError(
            "Нельзя перезаписывать шаблон"
        )

    html = template.read_text(encoding="utf-8")

    if 'id="search-quality"' in html:
        raise ValueError(
            "Секция качества уже существует"
        )

    html = html.replace(
        "Соответствие услуг запросу ещё не оценивали.",
        'Метрики качества представлены '
        '<a href="#search-quality">'
        'в аналитическом отчёте</a>.',
        1
    )

    start = html.find("<h2>")

    if start == -1:
        raise ValueError(
            "Не найдено место для вставки аналитики"
        )

    section = search_quality_section(
        report,
        agreement,
        evaluation
    )

    result = (
        html[:start]
        + section
        + html[start:]
    )

    output.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with output.open("x", encoding="utf-8") as file:
        file.write(result)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__
    )

    parser.add_argument(
        "--template",
        type=Path,
        default=TEMPLATE
    )

    parser.add_argument(
        "--report",
        type=Path,
        default=REPORTS / "search_metrics.json"
    )

    parser.add_argument(
        "--agreement",
        type=Path,
        default=REPORTS / "agreement.json"
    )

    parser.add_argument(
        "--evaluation",
        type=Path,
        default=REPORTS / "evaluation_reviewed.json"
    )

    parser.add_argument(
        "--out",
        type=Path,
        required=True
    )

    args = parser.parse_args()

    render(
        args.template,
        args.report,
        args.out,
        args.agreement,
        args.evaluation
    )

    print("Дашборд:", args.out)


if __name__ == "__main__":
    main()
