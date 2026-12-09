PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS snapshot (
 id INTEGER PRIMARY KEY,
 query TEXT NOT NULL, platform TEXT NOT NULL, city TEXT NOT NULL,
 category TEXT NOT NULL, source_url TEXT NOT NULL, round_date TEXT NOT NULL,
 fetched_at TEXT, final_url TEXT, http_status INTEGER, raw_html BLOB,
 status TEXT NOT NULL CHECK(status IN ('pending','download_error','parse_error','empty','ok')),
 UNIQUE(query, platform, city, category, source_url, round_date)
);
CREATE TABLE IF NOT EXISTS card (
 snapshot_id INTEGER NOT NULL REFERENCES snapshot(id), source_rank INTEGER NOT NULL,
 organic_rank INTEGER CHECK(organic_rank BETWEEN 1 AND 5),
 profile_url TEXT NOT NULL, name TEXT NOT NULL, raw_text TEXT NOT NULL,
 is_ad INTEGER NOT NULL CHECK(is_ad IN (0,1)),
 CHECK((organic_rank IS NULL) = is_ad),
 PRIMARY KEY(snapshot_id, source_rank), UNIQUE(snapshot_id, organic_rank)
);
CREATE TABLE IF NOT EXISTS annotation (
 snapshot_id INTEGER NOT NULL, source_rank INTEGER NOT NULL, reviewer TEXT NOT NULL,
 operation TEXT NOT NULL CHECK(operation IN ('0','1','2','unknown')),
 constraint_result TEXT NOT NULL CHECK(constraint_result IN ('yes','no','unknown','na')),
 evidence TEXT NOT NULL, PRIMARY KEY(snapshot_id,source_rank,reviewer),
 FOREIGN KEY(snapshot_id,source_rank) REFERENCES card(snapshot_id,source_rank)
);
CREATE TABLE IF NOT EXISTS log (
 id INTEGER PRIMARY KEY, snapshot_id INTEGER NOT NULL REFERENCES snapshot(id),
 at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, stage TEXT NOT NULL, message TEXT NOT NULL
);
