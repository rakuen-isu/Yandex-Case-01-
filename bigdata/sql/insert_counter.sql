INSERT INTO serp_counter
SELECT batch_id,
       query_type,
       COUNT(*),
       SUM(status = 'ok'),
       SUM(status = 'empty'),
       SUM(status = 'ok' AND organic BETWEEN 1 AND 4),
       SUM(status = 'ok' AND organic = 0),
       SUM(status = 'download_error'),
       SUM(status = 'parse_error'),
       SUM(organic),
       SUM(ads),
       SUM(organic - json_array_length(profiles))
FROM serp_fact
WHERE batch_id = ?
GROUP BY batch_id, query_type
