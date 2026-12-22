PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS serp_batch (
    batch_id TEXT PRIMARY KEY,
    provenance TEXT NOT NULL CHECK(provenance IN ('snapshot', 'replay')),
    round_date TEXT NOT NULL,
    fingerprint TEXT NOT NULL
);

-- round_date в serp_batch хранит дату фактического запуска реплея по UTC.
CREATE TABLE IF NOT EXISTS serp_experiment (
    batch_id TEXT PRIMARY KEY REFERENCES serp_batch ON DELETE CASCADE,
    anchor_date TEXT NOT NULL,
    experiment_date TEXT NOT NULL,
    offset_days INTEGER NOT NULL CHECK(offset_days > 0),
    UNIQUE(anchor_date, experiment_date)
);

CREATE TABLE IF NOT EXISTS serp_fact (
    batch_id TEXT NOT NULL REFERENCES serp_batch ON DELETE CASCADE,
    query TEXT NOT NULL,
    city TEXT NOT NULL,
    category TEXT NOT NULL,
    source_url TEXT NOT NULL,
    query_type TEXT NOT NULL,
    status TEXT NOT NULL,
    organic INTEGER NOT NULL,
    ads INTEGER NOT NULL,
    profiles TEXT NOT NULL,
    PRIMARY KEY (batch_id, query)
);

CREATE INDEX IF NOT EXISTS serp_comparable ON serp_fact(query, city, category, source_url);

-- n_ok включает короткие выдачи. n_empty_with_ads — выдачи без органики со статусом ok.
CREATE TABLE IF NOT EXISTS serp_counter (
    batch_id TEXT NOT NULL REFERENCES serp_batch ON DELETE CASCADE,
    query_type TEXT NOT NULL,
    n_scenarios INTEGER NOT NULL,
    n_ok INTEGER NOT NULL,
    n_empty INTEGER NOT NULL,
    n_short_top5 INTEGER NOT NULL,
    n_empty_with_ads INTEGER NOT NULL,
    n_download_error INTEGER NOT NULL,
    n_parse_error INTEGER NOT NULL,
    organic_cards_cnt INTEGER NOT NULL,
    ads_cards_cnt INTEGER NOT NULL,
    repeated_slots INTEGER NOT NULL,
    PRIMARY KEY (batch_id, query_type)
);

CREATE TABLE IF NOT EXISTS serp_overlap (
    batch_a TEXT NOT NULL REFERENCES serp_batch ON DELETE CASCADE,
    batch_b TEXT NOT NULL REFERENCES serp_batch ON DELETE CASCADE,
    query TEXT NOT NULL,
    common_profiles INTEGER NOT NULL,
    total_profiles INTEGER NOT NULL,
    CHECK (batch_a < batch_b),
    PRIMARY KEY (batch_a, batch_b, query)
);

CREATE INDEX IF NOT EXISTS serp_overlap_batch_b ON serp_overlap(batch_b);

CREATE VIEW IF NOT EXISTS serp_batch_summary AS
SELECT b.batch_id, b.provenance, b.round_date,
       SUM(n_scenarios) AS n_scenarios,
       SUM(n_ok+n_empty) AS n_available,
       SUM(n_ok) AS n_ok,
       SUM(n_empty+n_empty_with_ads) AS n_empty_organic,
       SUM(n_short_top5) AS n_short_top5,
       SUM(n_download_error+n_parse_error) AS n_unavailable,
       SUM(n_download_error) AS n_download_error,
       SUM(n_parse_error) AS n_parse_error,
       SUM(organic_cards_cnt) AS organic_cards_cnt,
       SUM(ads_cards_cnt) AS ads_cards_cnt,
       SUM(repeated_slots) AS repeated_slots,
       1.0*SUM(n_ok+n_empty)/SUM(n_scenarios) AS availability,
       1.0*SUM(organic_cards_cnt)/NULLIF(SUM(n_ok+n_empty), 0) AS mean_organic
FROM serp_counter AS c JOIN serp_batch AS b USING (batch_id)
GROUP BY b.batch_id;

CREATE VIEW IF NOT EXISTS serp_jaccard AS
SELECT o.batch_a, o.batch_b, a.provenance, o.query, o.common_profiles, o.total_profiles,
       1.0*o.common_profiles/NULLIF(o.total_profiles, 0) AS jaccard
FROM serp_overlap AS o JOIN serp_batch AS a ON a.batch_id=o.batch_a;
