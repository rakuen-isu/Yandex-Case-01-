# Дашборд качества поиска

Из корня проекта соберите автономный HTML. Для Windows вместо `python3` подойдёт `py -X utf8`. Используйте новое имя выходного файла при каждом запуске.

```sh
python3 demo/search_quality.py --out dashboard_reviewed.html
```

По умолчанию используются готовые отчёты `reports/search_metrics.json`, `reports/agreement.json` и `reports/evaluation_reviewed.json`. Для просмотра не нужны SQLite и Ollama. Метрики поиска и сверка с Gold должны иметь одинаковые ID прогона, модели, промпта и критериев.

## Исходный прогон до evidence.py

```sh
python3 demo/search_quality.py --report reports/search_metrics_raw.json --evaluation reports/evaluation_final.json --out dashboard_raw.html
```

## Интеграция с Big Data

Чтобы добавить раздел качества первого среза в HTML из `demo/render_dashboard.py`, передайте путь к этому файлу. Показатели нагрузочного эксперимента сохраняются отдельно от 235 пар первого среза.

```sh
python3 demo/search_quality.py --template /path/to/bigdata/dashboard.html --out dashboard_final.html
```

## Повторный расчёт из сохранённых ответов

Для этого шага нужны два внешних входа из комплекта Qwen235-v2. Первый — чистая база с Gold, второй — архив исходного прогона. Укажите свои пути вместо путей в примере. Следующие команды создают отдельный каталог и сохраняют все отчёты репозитория.

```sh
python3 eval/rescore.py --db ../Qwen235-v2/data/project.sqlite --archive ../Qwen235-v2/archive_2026-12-20/Qwen235_with_gold.zip --out review_run
python3 -m zipfile -e review_run/FOR_PASHA.zip review_run/export
python3 storage/search_metrics.py --db review_run/export/data/project.sqlite --output review_run/search_metrics.json
python3 demo/search_quality.py --report review_run/search_metrics.json --evaluation review_run/evaluation.json --out review_run/dashboard.html
```

`common_queries` и `by_platform_common` используют только запросы, по которым у всех площадок доступна выдача и оценены все органические карточки. `overall`, `by_platform` и `by_query_type` сохраняют статистику по всему срезу. У недоступных снимков нет оценки релевантности.

## Содержание

- Сравнение поисковых площадок.
- Нижние и верхние границы релевантности.
- Hit@5 и full_match.
- Доступность и ошибки парсинга.
- Jaccard по сценариям.
- Согласованность разметчиков и Cohen's kappa.
- Qwen vs Gold: accuracy, coverage, macro-F1.
- Матрицы ошибок и проблемные сценарии.
- Фильтры по площадке, типу запроса и статусу.

## Ограничения

Поисковые метрики после проверки опираются на сведения в карточке. Оценка `unknown` означает нехватку данных.
Контрольная выборка содержит 61 карточку и 39 ограничений.
Правила подбирали на этих же 61 парах. Для независимой оценки нужна новая выборка.
Реальный интервал между первым и повторным срезами — один день.

Генератор не изменяет SQLite и исходный HTML.
Внешние Python-зависимости не требуются.
