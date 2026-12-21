# Команда
1. Петрищев Павел Евгеньевич 558275 
2. Печерин Илья Александрович 558108
3. Нургалеев Роман Рустамович 558193
4. Кругляков Василий Сергеевич 561541
5. Шайдуллина Камила Финатовна 558176

# Кейс 01: Качество поиска исполнителей

Оценка релевантности органической выдачи (топ-5) при поиске исполнителей, проверка воспроизводимости оценки (ручная разметка + эталон + LLM) и исследование стоимости инкрементального обновления архива выдачи (Часть 2 · Big Data).

Репозиторий: `https://github.com/rakuen-isu/Yandex-Case-01-.git`

## Структура репозитория

```text
├── parser/
│   ├── CMakeLists.txt
│   ├── parser.cpp               # C++-парсер (одиночный и --batch режимы)
│   └── README-parser.md         # Сборка и запуск парсера
├── storage/
│   ├── schema.sql               # Схема SQLite (сценарии, снимки, карточки, пары, оценки, батчи)
│   └── export.py                # Выгрузка данных из SQLite
├── eval/
│   ├── score_cards.py           # Автоматическая оценка карточек (LLM)
│   └── README.md                # Инструкция по запуску оценки
├── data/
│   ├── example.json             # Пример входного/выходного JSON
│   ├── scored_v32.json          # Результаты прогона оценки
│   └── test_v32.sqlite          # Тестовая база SQLite
└── docs/
    ├── Scenarios.ods            # Таблица поисковых сценариев
    └── Критерии_качества_поиска_исполнителей.pdf  # Методика разметки и контракт JSON
```

## Схема хранения данных (`storage/schema.sql`)

Хранилище построено на SQLite с включённой проверкой внешних ключей (`PRAGMA foreign_keys = ON`):

- **`scenario`** — справочник поисковых сценариев (`query_type`, `additional_tags`, `operation`, `object`, `constraints_json`).
- **`snapshot`** — снимки выдачи по ключу `(query, platform, city, category, source_url, round_date)` со статусом, ошибками, контрольной суммой и сжатым HTML.
- **`card`** — извлечённые карточки с разделением органического `top5` и рекламы `ads`, а также нормализованным `profile_url_norm` для расчёта Jaccard.
- **`log`** — журнал этапов сбора, разбора и оценки.
- **`pair`** — пары «сценарий × органическая карточка» (без рекламы) с разбивкой выборки (`calibration`, `double_check_25`, `main`, `control`).
- **`annotation`** и **`annotation_constraint`** — независимые оценки разметчиков, эталон `gold` и ответы LLM без перезаписи первичных меток.
- **`batch_run`** и **`batch_counter`** — замеры времени, пиковой памяти и инкрементальные счётчики для Части 2.

## Быстрый старт

1. **Клонирование репозитория:**
   ```bash
   git clone https://github.com/rakuen-isu/Yandex-Case-01-.git
   cd Yandex-Case-01-
   ```
2. **Сбор выдачи (`parser/`):** сборка и параметры запуска описаны в [parser/README-parser.md](https://www.google.com/search?q=parser%2FREADME-parser.md).
3. **Хранение и выгрузка (`storage/`):**
   ```bash
   sqlite3 data/test_v32.sqlite < storage/schema.sql
   python3 storage/export.py data/test_v32.sqlite
   ```
4. **Оценка карточек (`eval/`):** параметры запуска `eval/score_cards.py` описаны в [eval/README.md](https://www.google.com/search?q=eval%2FREADME.md).

## Документация и методика

- Правила разметки, шкала `2 / 1 / 0 / unknown`, ограничения, контракт JSON и метрики описаны в [docs/Критерии\_качества\_поиска\_исполнителей.pdf](https://www.google.com/search?q=docs%2F%D0%9A%D1%80%D0%B8%D1%82%D0%B5%D1%80%D0%B8%D0%B8_%D0%BA%D0%B0%D1%87%D0%B5%D1%81%D1%82%D0%B2%D0%B0_%D0%BF%D0%BE%D0%B8%D1%81%D0%BA%D0%B0_%D0%B8%D1%81%D0%BF%D0%BE%D0%BB%D0%BD%D0%B8%D1%82%D0%B5%D0%BB%D0%B5%D0%B9.pdf).
- Список сценариев зафиксирован в [docs/Scenarios.ods](https://www.google.com/search?q=doc