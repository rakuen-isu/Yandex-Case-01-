# Search Quality Dashboard

## Расчёт поисковых метрик

python3 storage/search_metrics.py \
    --db /path/to/project.sqlite \
    --output reports/search_metrics.json

## Генерация дашборда

python3 demo/search_quality.py \
    --out dashboard.html

## Интеграция с Big Data

python3 demo/search_quality.py \
    --template /path/to/bigdata/dashboard.html \
    --out dashboard_final.html

## Входные отчёты

- reports/search_metrics.json
- reports/agreement.json
- reports/evaluation_final.json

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

Поисковые метрики рассчитаны по исходному прогону Qwen.
Контрольная выборка содержит 61 карточку и 39 ограничений.
Результаты постобработки модели анализируются отдельно.
Реальный интервал между первым и повторным срезами — один день.

Генератор не изменяет SQLite и исходный HTML.
Внешние Python-зависимости не требуются.
