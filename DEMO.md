# Живое демо ИТМО × Яндекс

Демо показывает импорт первого среза Яндекса, повторный импорт, оценку Qwen, инкрементальную аналитику и дашборд. Все команды выполняются из корня ветки `demo-bigdata`, кроме явно указанного запуска коллектора.

## 1. Сборка и импорт

Нужны CMake, C++17, зависимости парсера, Python 3.9+, SQLite CLI, unzip и jq. Зависимости описаны в [инструкции парсера](parser/README-parser.md).

```bash
cmake -S parser -B /tmp/itmo-demo-build -DCMAKE_BUILD_TYPE=Release
cmake --build /tmp/itmo-demo-build -j 4
bin=/tmp/itmo-demo-build/parser

archive="$HOME/yandex-case-input/SPb_first_slice_yandex.zip"
if [[ ! -f "$archive" ]]; then archive="$PWD/SPb_first_slice_yandex.zip"; fi
mkdir -p data/bigdata/snapshots/yandex data/demo
unzip -nq "$archive" -d data/bigdata/snapshots/yandex
first=data/bigdata/snapshots/yandex/2026-12-20
second=data/repeat_slice/snapshots/yandex/2026-12-21
latest=data/bigdata/snapshots/yandex/2026-12-22
python3 parser/check_snapshot.py "$first" --scenarios data/first_slice/config/scenarios.json

demo=$(mktemp -d data/demo/run.XXXXXX)
db="$demo/yandex.sqlite"
sqlite3 "$db" < storage/schema.sql
python3 storage/import_scenarios.py --db "$db" --ods docs/Scenarios.ods \
  --metadata data/first_slice/scenario_metadata.json
python3 storage/import_snapshot.py --db "$db" --folder "$first"
sqlite3 "$db" .dump > "$demo/first-import.sql"
python3 storage/import_snapshot.py --db "$db" --folder "$first"
sqlite3 "$db" .dump > "$demo/second-import.sql"
cmp "$demo/first-import.sql" "$demo/second-import.sql" && echo 'Повторный импорт идентичен'
sqlite3 "$db" 'PRAGMA integrity_check; PRAGMA foreign_key_check;'

python3 storage/export.py --db "$db" --serp-out "$demo/serp.json" --pairs-out "$demo/pairs.jsonl"
wc -l "$demo/pairs.jsonl"
python3 eval/run_batch.py --db "$db" --check-input
```

Первый импорт добавляет 24 снимка. Повторный пропускает все 24, а `cmp` сравнивает содержимое всей базы, включая карточки, HTML и журнал. Экспорт создаёт 120 пар §7.2, из них 31 в выборке двойной разметки. Вход Qwen содержит 70 условий. Архив в корне использован как запасной путь, так как каталог `~/yandex-case-input` был пуст. Его SHA-256 — `5df4d6e056aed975d2694819fd8c3fc3a0838daf71ccc648eaadae2a6c0d71e7`. Дамп нужен для доказательства повторного импорта и хранится в игнорируемом каталоге.

## 2. Qwen через Tailscale

При доступности компьютера Василия введите согласованный базовый URL Ollama в текущей оболочке. Сначала проверьте наличие модели.

```bash
read -rsp 'URL Ollama в Tailscale: ' CASE01_OLLAMA_HOST
printf '\n'
curl --noproxy '*' -fsS --max-time 8 "${CASE01_OLLAMA_HOST%/}/api/tags" \
  | jq -e '.models | any((.name == "qwen3:8b" or .model == "qwen3:8b") and (.digest | length > 0))'
python3 -X utf8 -u eval/run_batch.py --db "$db" --host "$CASE01_OLLAMA_HOST" \
  --model qwen3:8b --timeout 120
unset CASE01_OLLAMA_HOST
```

`run_batch.py` печатает каталог `eval/runs/<идентификатор>/`. Прогон оценивает 10 пробных пар, проверяет повтор из кэша и обрабатывает остальные. Повтор той же команды продолжает работу с кэшем. Результат для дашборда — `project.sqlite` из напечатанного каталога. Готовый ZIP проверяется командой `python3 eval/run_batch.py --verify eval/runs/<идентификатор>/FOR_PASHA.zip`. Введите выданный командой базовый URL целиком. URL остаётся в локальной оболочке. Проверка SQLite с тестовыми ответами запускается отдельно и работает в памяти.

Прогон 22 декабря через Tailscale завершился с покрытием **120/120**.
В итоговой SQLite 70 результатов по условиям и 120 уникальных оценок.
Распределение решений модели: 71 `exact`, 4 `not_exact`, 45 `unknown`.
Проверены цитаты и условия, повтор из кэша, согласованность журнала с SQLite
и неизменность исходных данных. Версия промпта — `4.2.1-75fb2bb3d54d`,
методика — 1.1. Готовая локальная база — `data/demo/qwen.sqlite`, отчёт
пакетного запуска — `data/demo/qwen-report.json`.

## 3. Сбор и аналитика

[Конфиг](data/bigdata/scenarios-yandex-100.json) содержит 100 уникальных фраз и 100 уникальных URL. Воспроизвести его можно командой `python3 parser/scenarios_from_ods.py --search --expand 100 --out /tmp/itmo-yandex-100.json`. Для новой сетевой партии при разрешённом доступе используйте такую команду. Здесь 100 — верхняя граница одной демонстрационной партии. Правила путей опубликованы в [robots.txt](https://uslugi.yandex.ru/robots.txt).

```bash
(cd data/bigdata && "$bin" --batch scenarios-yandex-100.json --daily-limit 100)
python3 parser/check_snapshot.py "data/bigdata/snapshots/yandex/$(date -u +%F)" \
  --scenarios data/bigdata/scenarios-yandex-100.json
```

Сбор пишет `result.json` по §7.1, журнал попыток и `raw/` в `data/bigdata/snapshots/yandex/YYYY-MM-DD/` по UTC. Счётчик резервирует сетевую попытку перед запросом, включая попытку, прерванную аварийно. В каталоге одной партии действует блокировка писателя. При повторном запуске готовые `ok` и `empty` пропускаются. С паузой в две секунды парсер прекращает запросы при капче, HTTP 403, HTTP 429, завершении суток UTC или исчерпании счётчика. В режиме с лимитом перенаправления сохраняются как ответы и не создают дополнительных запросов. Лимит относится к одному каталогу сбора.

В партии 22 декабря записаны 100 сетевых попыток и 100 ответов HTTP 200. Проверка
конфига, строгих полей §7.1 и SHA-256 исходных HTML прошла. Коллектор вернул
код 1 из-за одного `parse_error` по запросу «Сантехник недорого в СПб».
Первая карточка содержит ссылку-переход без прямого URL профиля. Сегодняшний
снимок уже сохранён локально, поэтому на защите используйте его каталог.

Последовательно добавьте исторические срезы и сегодняшний снимок. Исходные HTML для среза 21 декабря хранятся отдельно, его результат и журнал доступны в Git.

```bash
analytics="$demo/analytics.sqlite"
python3 bigdata/analyze.py --db "$analytics" "$first"
python3 bigdata/analyze.py --db "$analytics" "$second"
python3 bigdata/analyze.py --db "$analytics" "$latest"
sqlite3 -header -column "$analytics" 'SELECT * FROM serp_batch_summary ORDER BY round_date;'
sqlite3 -header -column "$analytics" \
  'SELECT batch_a,batch_b,COUNT(jaccard) n,ROUND(AVG(jaccard),3) mean_jaccard
   FROM serp_jaccard GROUP BY batch_a,batch_b ORDER BY batch_a,batch_b;'
```

`serp_fact` хранит статусы, длины топ-5 и множества нормализованных URL. `serp_counter` хранит агрегаты по партии и типу запроса. Для расширенных запросов без зафиксированного типа используется `unclassified`. Транзакция сохраняет метрики изменённой партии и пересечение с сопоставимыми старыми партиями по ключу «запрос, город, категория, URL». Ранее загруженные факты читаются из SQLite. При повторе идентичного входа счётчики не меняются. При обновлении снимка за ту же дату его счётчики и пересечения пересчитываются. Полный пересчёт выбранного происхождения — `bigdata/analyze.py --rebuild` со всеми его партиями.

Доступность = (`ok` + `empty`) / число наблюдений в журнале. HTTP-ошибки, капча, проблемы сети и разбора считаются недоступными. Короткая выдача имеет 1–4 органические позиции. Пустая органика включает подтверждённое `empty` и выдачу только с рекламой. Средняя длина берётся по доступным выдачам. Повторы внутри выдачи — разность числа органических позиций и числа уникальных профилей. Для Жаккара берутся множества органических профилей двух доступных снимков. Объединение двух пустых множеств даёт неопределённое значение `NULL` и исключается из среднего. Для неполной партии покажите отдельно покрытие плана и доступность наблюдавшихся запросов.

## 4. Тестовые интервалы, замеры и дашборд

Скрипт ниже запускает отдельные процессы для замеров. На Linux wall time включает запуск процесса и запись SQLite, а `wait4` даёт пиковый RSS. Для реальных снимков замеряется вычисление из JSON и журнала, а для первого дня отдельно измеряется C++-разбор всех 24 исходных HTML. Три регрессионных реплея по 100 сценариев проверяют полные, короткие и пустые выдачи.

Две дополнительные партии моделируют повторный запуск через 7 и 14 дней от 22 декабря. В каждой C++ локально обрабатывает 100 сценариев того же конфига на синтетических HTML. В журнале и имени каталога сохраняется фактическая дата запуска UTC. Условная дата, исходная дата и интервал в днях лежат в `experiment.json` рядом с результатом и в таблице `serp_experiment`. Моделируемые партии сравниваются друг с другом. Сетевой счётчик от реплеев не меняется.

```bash
python3 bigdata/benchmark.py --parser "$bin" --replays-dir data/bigdata/replays \
  --out "$demo/benchmark.json" "$first" "$second" "$latest" > "$demo/replays.txt"
mapfile -t replays < <(tail -n +2 "$demo/replays.txt")
python3 bigdata/analyze.py --db "$analytics" --replay "${replays[@]:0:3}"
python3 bigdata/analyze.py --db "$analytics" --replay "${replays[3]}"
python3 bigdata/analyze.py --db "$analytics" --replay "${replays[4]}"
python3 bigdata/analyze.py --db "$analytics" --replay "${replays[4]}" # обработано 0
sqlite3 -header -column "$analytics" \
  'SELECT batch_id,round_date,experiment_date,offset_days,n_scenarios,n_short_top5,n_empty_organic
   FROM serp_batch_summary JOIN serp_experiment USING(batch_id) ORDER BY offset_days;'
python3 bigdata/test_bigdata.py --replays "${replays[@]}" --archive "$first" "$second" "$latest"
CASE01_TEST_DB="$db" python3 -m unittest discover -s eval -p 'test_*.py' -v
python3 bigdata/test_collection.py "$bin"
[[ -f parser/test_parser.py ]] || git show c667591^:parser/test_parser.py > parser/test_parser.py
python3 parser/test_parser.py "$bin" "$first/raw/1.html" --ods docs/Scenarios.ods

score_db="$db"
if [[ -f data/demo/qwen.sqlite ]]; then score_db=data/demo/qwen.sqlite; fi
# Для нового проверенного прогона используйте eval/runs/.../project.sqlite в score_db.
python3 demo/render_dashboard.py --db "$score_db" --analytics "$analytics" \
  --benchmark "$demo/benchmark.json" --out "$demo/dashboard.html"
```

Откройте `dashboard.html` из рабочего каталога `$demo`. В верхней части HTML-витрины команды появятся покрытие и распределение решений Qwen, оценки по карточкам, реальные метрики и явно помеченный тестовый эксперимент. Фиксированный фактический прогон замеров сохранён в [benchmark.json](data/bigdata/benchmark.json).

## Результаты для защиты

| Дата | Доступно | Органических карточек |
|---|---:|---:|
| 20.12.2026 | 24/24 | 120 |
| 21.12.2026 | 8/8 | 40 |
| 22.12.2026 | 99/100 | 495 |

Доступная выдача во всех трёх партиях содержит пять органических карточек.
Средний Жаккар 20→21 декабря — 0,565 по 8 сценариям, 20→22 декабря — 0,413
по 24, 21→22 декабря — 0,292 по 8. Реальный корпус содержит 132 наблюдения
за три даты. Объём 100 сценариев достигнут 22 декабря. ТЗ требует такой объём
в каждую из трёх дат.

| Тестовая партия | Фактический запуск UTC | Условная дата | Сценариев | Коротких | Пустых |
|---|---|---|---:|---:|---:|
| D+7 | 22.12.2026 | 29.12.2026 | 100 | 20 | 10 |
| D+14 | 22.12.2026 | 05.01.2027 | 100 | 20 | 20 |

У эксперимента 100 сопоставимых сценариев. Жаккар определён для 90 из них,
среднее 0,231. В повторном добавлении D+14 обработано 0 наблюдений.
Добавление D+14 заняло 0,155 с, полный пересчёт D+7 и D+14 — 0,182 с,
пиковый RSS — 25,2 МиБ в обоих замерах.
Независимый расчёт совпал с инкрементальным и с полным пересчётом для
132 реальных и 500 тестовых наблюдений. Прошли 6 тестов аналитики, проверка
лимита сборщика на локальном сервере, C++-регрессии и 14 интеграционных тестов
Qwen/SQLite/дашборда на тестовых ответах. Замеры содержат по одному прогону
на операцию, включая запуск процесса и ввод-вывод. На малом объёме время
старта заметно, поэтому их следует показывать как измерения этой выборки.

## Сценарий защиты на 4–5 минут

1. **30 секунд.** Покажите исходную витрину Камилы и объясните разделение `top5` и `ads`. На первом срезе Яндекса 24 запроса и 120 органических карточек. Результаты качества оцениваются по карточке и условиям сценария.
2. **45 секунд.** Покажите проверку §7.1, два импорта и `cmp`. База после повтора полностью совпала. Покажите 120 строк пар и 70 условий Qwen.
3. **45 секунд.** Откройте готовую базу `data/demo/qwen.sqlite`. Покажите 120/120 в дашборде, одну оценку с рангом и условиями и распределение решений модели. Для сравнения с экспертами нужны ручные и эталонные метки.
4. **60 секунд.** Добавьте D+14 после D+7 в SQLite. Покажите обе колонки дат, короткие и пустые выдачи, затем раскройте Жаккар. Для двух наборов профилей счётчик хранит пересечение и объединение, а Жаккар получается делением.
5. **60 секунд.** Покажите результаты независимого расчёта и таблицу времени/RSS. Тест сравнивает каждый счётчик и каждое пересечение, включая повторные профили, пустые выдачи, ошибки и откат при невалидном вводе. Поясните происхождение тестовых партий и ограничения реального корпуса.
