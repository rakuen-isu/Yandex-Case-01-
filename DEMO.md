# Живое демо — Кейс 01: Качество поиска исполнителей

Короткая инструкция для воспроизведения основных этапов проекта. Все команды выполняются из корня репозитория (ветка `main`).

## 1. Проверка хранилища и повторного импорта (офлайн)

```bash
# Создание базы и импорт сценариев
sqlite3 data/demo/yandex.sqlite < storage/schema.sql
python3 storage/import_scenarios.py \
  --db data/demo/yandex.sqlite \
  --ods docs/Scenarios.ods \
  --metadata data/first_slice/scenario_metadata.json

# Импорт снимка (повторный запуск не создаёт дубликатов)
python3 storage/import_snapshot.py \
  --db data/demo/yandex.sqlite \
  --folder data/bigdata/snapshots/yandex/2026-12-20

# Экспорт пар «сценарий × карточка» (без рекламы)
python3 storage/export.py \
  --db data/demo/yandex.sqlite \
  --serp-out data/demo/serp.json \
  --pairs-out data/demo/pairs.jsonl

# Проверка входа для LLM без запуска модели
python3 eval/run_batch.py --db data/demo/yandex.sqlite --check-input