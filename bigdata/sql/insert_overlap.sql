INSERT INTO serp_overlap
SELECT min(a.batch_id, b.batch_id),
       max(a.batch_id, b.batch_id),
       a.query,
       (
           SELECT COUNT(*)
           FROM json_each(a.profiles) AS x
           JOIN json_each(b.profiles) AS y ON x.value = y.value
       ),
       (
           SELECT COUNT(*)
           FROM (
               SELECT value FROM json_each(a.profiles)
               UNION
               SELECT value FROM json_each(b.profiles)
           )
       )
FROM serp_fact AS a
JOIN serp_fact AS b USING (query, city, category, source_url)
JOIN serp_batch AS ba ON ba.batch_id = a.batch_id
JOIN serp_batch AS bb ON bb.batch_id = b.batch_id AND ba.provenance = bb.provenance
LEFT JOIN serp_experiment AS ea ON ea.batch_id = a.batch_id
LEFT JOIN serp_experiment AS eb ON eb.batch_id = b.batch_id
WHERE a.batch_id = ?
  AND b.batch_id <> a.batch_id
  AND ea.anchor_date IS eb.anchor_date
  AND a.status IN ('ok', 'empty')
  AND b.status IN ('ok', 'empty')
