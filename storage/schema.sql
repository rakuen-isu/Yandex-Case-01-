PRAGMA foreign_keys = ON;

-- 1. Сценарии запросов (фиксируются до сбора и не меняются после получения выдачи)
CREATE TABLE IF NOT EXISTS scenario (
    query            TEXT PRIMARY KEY,
    query_type       TEXT NOT NULL CHECK(query_type IN (
                         'general_service',     -- общая услуга
                         'specific_operation',  -- конкретная операция
                         'object_or_brand',     -- объект или бренд
                         'constrained'          -- запрос с ограничением
                     )),
    additional_tags  TEXT NOT NULL DEFAULT '[]', -- JSON-массив доп. тегов типов
    operation        TEXT NOT NULL,              -- выделенное действие/услуга
    object           TEXT NOT NULL,              -- вид техники / деталь / тип устройства
    constraints_json TEXT NOT NULL DEFAULT '[]', -- JSON-массив: [{"key": "home_visit", "value": "на дому"}]
    created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 2. Снимки поисковой выдачи (сырые ответы не перезаписываются)
CREATE TABLE IF NOT EXISTS snapshot (
    id           INTEGER PRIMARY KEY,
    query        TEXT NOT NULL REFERENCES scenario(query),
    platform     TEXT NOT NULL,
    city         TEXT NOT NULL,
    category     TEXT NOT NULL,
    source_url   TEXT NOT NULL,
    round_date   TEXT NOT NULL,                  -- YYYY-MM-DD
    round_tag    TEXT NOT NULL DEFAULT 'part1',  -- part1 / part1_repeat / part2
    fetched_at   TEXT,
    final_url    TEXT,
    http_status  INTEGER,
    raw_html_gz  BLOB,                           -- zlib.compress(raw_html) для экономии места в Части 2
    raw_sha256   TEXT,                           -- контроль неизменности исходного ответа
    status       TEXT NOT NULL CHECK(status IN (
                     'pending', 'download_error', 'parse_error', 'empty', 'ok'
                 )),
    UNIQUE(query, platform, city, category, source_url, round_date)
);

CREATE INDEX IF NOT EXISTS idx_snapshot_round ON snapshot(platform, round_date, status);

-- 3. Карточки из выдачи (органика top5 и реклама ads разделены жёстко)
CREATE TABLE IF NOT EXISTS card (
    snapshot_id      INTEGER NOT NULL REFERENCES snapshot(id) ON DELETE CASCADE,
    source_rank      INTEGER NOT NULL,           -- позиция в сырой выдаче (1..N)
    organic_rank     INTEGER CHECK(organic_rank BETWEEN 1 AND 5),
    is_ad            INTEGER NOT NULL CHECK(is_ad IN (0, 1)),
    profile_url      TEXT NOT NULL,
    profile_url_norm TEXT NOT NULL,              -- нормализованный URL (без query-параметров) для Jaccard
    name             TEXT NOT NULL,
    raw_text         TEXT NOT NULL,
    CHECK((organic_rank IS NULL) = is_ad),
    PRIMARY KEY(snapshot_id, source_rank),
    UNIQUE(snapshot_id, organic_rank)
);

CREATE INDEX IF NOT EXISTS idx_card_profile ON card(profile_url_norm);

-- 4. Журнал загрузок и разбора (Часть 1 и Часть 2)
CREATE TABLE IF NOT EXISTS log (
    id          INTEGER PRIMARY KEY,
    snapshot_id INTEGER NOT NULL REFERENCES snapshot(id) ON DELETE CASCADE,
    at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    stage       TEXT NOT NULL CHECK(stage IN ('download', 'parse', 'eval', 'export')),
    status      TEXT NOT NULL,
    message     TEXT NOT NULL
);

-- 5. Пары «сценарий × органическая карточка» (создаются до разметки; ads сюда не попадают)
CREATE TABLE IF NOT EXISTS pair (
    pair_id      TEXT PRIMARY KEY,               -- например: "{snapshot_id}:{source_rank}" или детерминированный UUID/hash
    snapshot_id  INTEGER NOT NULL,
    source_rank  INTEGER NOT NULL,
    split_tag    TEXT NOT NULL DEFAULT 'main' CHECK(split_tag IN (
                     'calibration',     -- 8-12 калибровочных пар
                     'double_check_25', -- >=25% выборка для слепой двойной разметки
                     'main',            -- остальной массив
                     'control'          -- синтетические/контрольные кейсы
                 )),
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(snapshot_id, source_rank),
    FOREIGN KEY(snapshot_id, source_rank) REFERENCES card(snapshot_id, source_rank) ON DELETE CASCADE
);

-- 6. Оценки (люди A/B, эталон gold и LLM; первичные оценки не перезаписываются)
CREATE TABLE IF NOT EXISTS annotation (
    id                 INTEGER PRIMARY KEY,
    pair_id            TEXT NOT NULL REFERENCES pair(pair_id) ON DELETE CASCADE,
    annotator_id       TEXT NOT NULL,            -- 'human_a', 'human_b', 'gold', 'qwen', 'kimi'
    annotator_kind     TEXT NOT NULL CHECK(annotator_kind IN ('human', 'gold', 'llm')),
    rubric_version     TEXT NOT NULL DEFAULT '1.1',
    model_version      TEXT NOT NULL DEFAULT '', -- '' для людей, точный ID модели для LLM
    prompt_version     TEXT NOT NULL DEFAULT '', -- '' для людей, версия промпта для LLM
    operation_score    TEXT NOT NULL CHECK(operation_score IN ('0', '1', '2', 'unknown')),
    operation_evidence TEXT NOT NULL DEFAULT '[]', -- JSON: [{"path": "card.raw_text", "quote": "..."}]
    operation_reason   TEXT NOT NULL,
    full_match         TEXT NOT NULL CHECK(full_match IN ('exact', 'not_exact', 'unknown')),
    raw_output         TEXT,                     -- сырой ответ модели до валидации
    validation_status  TEXT NOT NULL DEFAULT 'valid' CHECK(validation_status IN (
                           'valid', 'retried_valid', 'schema_error', 'quote_error', 'manual'
                       )),
    created_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(pair_id, annotator_id, rubric_version, model_version, prompt_version)
);

CREATE INDEX IF NOT EXISTS idx_annotation_pair ON annotation(pair_id, annotator_id);

-- 7. Оценка отдельных ограничений запроса (0..N на каждую оценку)
CREATE TABLE IF NOT EXISTS annotation_constraint (
    annotation_id  INTEGER NOT NULL REFERENCES annotation(id) ON DELETE CASCADE,
    constraint_key TEXT NOT NULL,                -- home_visit, brand, district, budget, deadline, other
    expected_value TEXT NOT NULL DEFAULT '',
    result         TEXT NOT NULL CHECK(result IN ('yes', 'no', 'unknown')),
    evidence       TEXT NOT NULL DEFAULT '[]',   -- JSON: [{"path": "card.raw_text", "quote": "..."}]
    reason         TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(annotation_id, constraint_key)
);

-- 8. Замеры и инкрементальные счётчики для Части 2 (Big Data)
CREATE TABLE IF NOT EXISTS batch_run (
    id              INTEGER PRIMARY KEY,
    run_name        TEXT NOT NULL,
    mode            TEXT NOT NULL CHECK(mode IN ('incremental', 'full_rebuild')),
    round_date      TEXT,
    platform        TEXT,
    snapshots_count INTEGER NOT NULL,
    elapsed_sec     REAL NOT NULL,
    peak_memory_mb  REAL NOT NULL,
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS batch_counter (
    platform          TEXT NOT NULL,
    round_date        TEXT NOT NULL,
    query_type        TEXT NOT NULL,
    n_scenarios       INTEGER NOT NULL,
    n_ok              INTEGER NOT NULL,
    n_empty           INTEGER NOT NULL,
    n_short_top5      INTEGER NOT NULL,          -- 1..4 карточки при status='ok'
    n_download_error  INTEGER NOT NULL,
    n_parse_error     INTEGER NOT NULL,
    organic_cards_cnt INTEGER NOT NULL,
    ads_cards_cnt     INTEGER NOT NULL,
    updated_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(platform, round_date, query_type)
);