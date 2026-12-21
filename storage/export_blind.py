
import argparse
import json
import sqlite3

from contextlib import closing
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.utils import get_column_letter


CALIBRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / "data"
    / "calibration_pairs.json"
)


def format_sheet(ws, widths, editable_from=None):
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions

    for i, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width

    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="243B53")
        cell.alignment = Alignment(wrap_text=True)

    ws.row_dimensions[1].height = 32

    for row in ws.iter_rows(min_row=2):
        ws.row_dimensions[row[0].row].height = 100

        for cell in row:
            cell.alignment = Alignment(
                vertical="top",
                wrap_text=True
            )

            if editable_from and cell.column >= editable_from:
                cell.fill = PatternFill(
                    "solid", fgColor="FFF2CC"
                )


def add_dropdown(ws, column, values):
    validation = DataValidation(
        type="list",
        formula1='"' + ",".join(values) + '"',
        allow_blank=True
    )

    validation.showErrorMessage = True
    validation.errorTitle = "Некорректная оценка"
    validation.error = "Выберите значение из списка."
    validation.errorStyle = "stop"

    ws.add_data_validation(validation)

    if ws.max_row >= 2:
        validation.add(
            f"{column}2:{column}{ws.max_row}"
        )


def append_safe(ws, values):
    for value in values:
        if isinstance(value, str) and len(value) > 32767:
            raise ValueError(
                "Текст превышает допустимую длину ячейки Excel"
            )

    ws.append(values)

    for cell in ws[ws.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def load_calibration_ids():
    if not CALIBRATION_PATH.is_file():
        raise FileNotFoundError(
            f"Не найдена зафиксированная выборка: "
            f"{CALIBRATION_PATH}"
        )

    ids = json.loads(
        CALIBRATION_PATH.read_text(encoding="utf-8")
    )

    if (
        not isinstance(ids, list)
        or len(ids) != 10
        or not all(
            isinstance(pair_id, str) and pair_id.strip()
            for pair_id in ids
        )
        or len(set(ids)) != 10
    ):
        raise ValueError(
            "Некорректная калибровочная выборка"
        )

    return ids


def load_pairs(db, calibration=False):
    rows = db.execute("""
        SELECT
            p.pair_id,
            s.platform,
            s.query,
            sc.operation,
            sc.object,
            sc.constraints_json,
            c.name,
            c.raw_text,
            c.profile_url
        FROM pair p
        JOIN snapshot s
            ON s.id = p.snapshot_id
        JOIN scenario sc
            ON sc.query = s.query
        JOIN card c
            ON c.snapshot_id = p.snapshot_id
            AND c.source_rank = p.source_rank
        WHERE p.split_tag = ?
            AND c.is_ad = 0
            AND s.status = 'ok'
        ORDER BY p.pair_id
    """, (
        "main" if calibration else "double_check_25",
    )).fetchall()

    if not calibration:
        return rows

    ids = load_calibration_ids()

    by_id = {
        row[0]: row
        for row in rows
    }

    missing = set(ids) - set(by_id)

    if missing:
        raise ValueError(
            f"Отсутствуют калибровочные пары: "
            f"{sorted(missing)}"
        )

    return [by_id[pair_id] for pair_id in ids]


def export_blind(db, output, calibration=False):
    rows = load_pairs(db, calibration)

    if not rows:
        raise ValueError("Нет пар для разметки")

    wb = Workbook()

    operations = wb.active
    operations.title = "Операции"

    constraints = wb.create_sheet("Ограничения")
    instructions = wb.create_sheet("Инструкция")

    operations.append([
        "pair_id",
        "Площадка",
        "Запрос",
        "Операция",
        "Объект",
        "Исполнитель",
        "Текст карточки",
        "Оценка операции",
        "Цитата",
        "Обоснование"
    ])

    constraints.append([
        "pair_id",
        "Запрос",
        "Тип ограничения",
        "Значение",
        "Текст карточки",
        "Оценка ограничения",
        "Цитата",
        "Обоснование"
    ])

    constraint_count = 0

    for row in rows:
        (
            pair_id, platform, query,
            operation, obj, conditions,
            name, raw_text, profile_url
        ) = row

        append_safe(operations, [
            pair_id,
            platform,
            query,
            operation,
            obj,
            name,
            raw_text,
            None,
            None,
            None
        ])

        for condition in json.loads(conditions):
            append_safe(constraints, [
                pair_id,
                query,
                condition["key"],
                condition["value"],
                raw_text,
                None,
                None,
                None
            ])

            constraint_count += 1

    format_sheet(
        operations,
        [12, 22, 32, 24, 22, 30, 85, 20, 45, 45],
        editable_from=8
    )

    format_sheet(
        constraints,
        [12, 32, 22, 24, 85, 22, 45, 45],
        editable_from=6
    )

    add_dropdown(
        operations, "H", ["0", "1", "2", "unknown"]
    )

    add_dropdown(
        constraints, "F", ["yes", "no", "unknown"]
    )

    rules = [
        ("Правило", "Описание"),

        ("Версия методики", "1.1"),

        ("Режим",
         "Калибровочная разметка" if calibration
         else "Независимая слепая разметка"),

        ("Независимость",
         "Не обсуждайте оценки с другим разметчиком "
         "до завершения первичной разметки."),

        ("Источник",
         "Используйте только предоставленный текст карточки. "
         "Название исполнителя само по себе "
         "не подтверждает услугу."),

        ("Внешние сведения",
         "Не открывайте профиль исполнителя и не "
         "используйте сведения из интернета."),

        ("Рейтинг",
         "Рейтинг, отзывы и позиция в выдаче "
         "не повышают релевантность."),

        ("Заполнение",
         "Заполняйте только жёлтые ячейки. "
         "Все оценки и обоснования обязательны."),

        ("Операция: 2",
         "Подтверждена нужная операция на нужном объекте "
         "или её однозначный смысловой эквивалент. "
         "Для общего запроса достаточно подходящей общей услуги."),

        ("Операция: 1",
         "Подтверждена родственная услуга на нужном объекте, "
         "но конкретная операция не заявлена."),

        ("Операция: 0",
         "Явно указана другая задача, другой объект "
         "или прямой отказ от нужной операции."),

        ("Операция: unknown",
         "Недостаточно информации для выбора 0, 1 или 2 "
         "либо имеется неразрешимое противоречие."),

        ("Граница 1 и unknown",
         "1 — известна связь услуги с нужным объектом. "
         "unknown — недостаточно сведений даже "
         "для установления такой связи."),

        ("Отсутствие сведений",
         "Отсутствие нужной фразы само по себе "
         "не означает оценку 0."),

        ("Прямой отказ",
         "Явный отказ от требуемой операции "
         "имеет приоритет и означает 0."),

        ("Несколько услуг",
         "Выбирайте наиболее релевантную подтверждённую "
         "услугу. Не суммируйте баллы и не объединяйте "
         "услуги для разных объектов."),

        ("Диагностика",
         "Диагностика не равна замене. "
         "Условная замена после диагностики считается "
         "подтверждённой, если её явно предлагают."),

        ("Ограничение: yes",
         "Условие явно подтверждено для нужной работы."),

        ("Ограничение: no",
         "Условие явно нарушено."),

        ("Ограничение: unknown",
         "Недостаточно информации для подтверждения "
         "или опровержения условия."),

        ("Выезд",
         "Выезд для нужной работы должен быть подтверждён. "
         "Адрес исполнителя или выезд только для диагностики "
         "не подтверждают выполнение работы на дому."),

        ("Бренд",
         "Конкретный бренд или все марки нужного объекта — yes. "
         "Явное исключение бренда — no. "
         "Многие марки или отсутствие сведений — unknown."),

        ("Город и район",
         "Требуется подтверждение территории обслуживания. "
         "Адрес офиса сам по себе недостаточен."),

        ("Бюджет",
         "Цена должна относиться к нужному объёму работы. "
         "Цена от указанной суммы не гарантирует итоговую цену. "
         "Не придумывайте ценовой порог для слова недорого."),

        ("Срок",
         "График работы не подтверждает срок выполнения "
         "конкретной услуги."),

        ("Другие условия",
         "Проверяйте каждое явно заданное условие отдельно. "
         "Не добавляйте собственные ограничения."),

        ("Область условия",
         "Не переносите условия одной услуги на другую."),

        ("Противоречия",
         "Более конкретное указание для нужной работы "
         "важнее общего. Если противоречие неразрешимо, "
         "выбирайте unknown."),

        ("Цитата",
         "Вставляйте точный непрерывный фрагмент raw_text "
         "без изменений. Не выдумывайте доказательства. "
         "При отсутствии доказательства оставьте поле пустым."),

        ("Обоснование",
         "Кратко объясните каждую оценку, "
         "включая unknown."),

        ("Идентификаторы",
         "Не изменяйте pair_id и исходные данные."),

        ("Итог: exact",
         "Операция равна 2, все ограничения yes "
         "или ограничения отсутствуют."),

        ("Итог: not_exact",
         "Операция равна 0 или 1 "
         "либо имеется хотя бы одно ограничение no."),

        ("Итог: unknown",
         "Нет оснований для exact или not_exact."),

        ("Итоговая оценка",
         "Рассчитывается автоматически. "
         "Вручную заполнять её не требуется.")
    ]

    if calibration:
        rules.append((
            "Калибровка",
            "После заполнения обсудите оценки совместно. "
            "Эти пары не входят в расчёт независимого согласия."
        ))
    else:
        rules.append((
            "Слепая разметка",
            "Не смотрите оценки Qwen или второго участника. "
            "Передайте заполненный файл координатору "
            "до обсуждения расхождений."
        ))

    for rule in rules:
        append_safe(instructions, rule)

    format_sheet(instructions, [28, 100])

    for i in range(2, instructions.max_row + 1):
        instructions.row_dimensions[i].height = 65

    output.parent.mkdir(parents=True, exist_ok=True)

    try:
        wb.save(output)
    finally:
        wb.close()

    print(
        "Режим:",
        "калибровка" if calibration else "двойная разметка"
    )
    print(f"Пар: {len(rows)}")
    print(f"Ограничений: {constraint_count}")
    print(f"Файл: {output}")


def main():
    parser = argparse.ArgumentParser(
        description="Экспорт для слепой двойной разметки"
    )

    parser.add_argument(
        "--db",
        required=True,
        type=Path
    )

    parser.add_argument(
        "--output",
        required=True,
        type=Path
    )

    parser.add_argument(
        "--calibration",
        action="store_true",
        help="Экспорт зафиксированных калибровочных пар"
    )

    args = parser.parse_args()

    if not args.db.is_file():
        parser.error("База данных не найдена")

    if args.output.suffix.lower() != ".xlsx":
        parser.error("Ожидается файл .xlsx")

    if args.output.exists():
        parser.error("Выходной файл уже существует")

    uri = args.db.resolve().as_uri() + "?mode=ro"

    with closing(sqlite3.connect(uri, uri=True)) as db:
        export_blind(
            db,
            args.output,
            args.calibration
        )


if __name__ == "__main__":
    main()
