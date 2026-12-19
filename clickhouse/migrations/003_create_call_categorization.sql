-- One category/sub-category label per call (not per checklist item; see call_audit_parameters).
-- A re-analysis is a new row with a new analysis_run_id; is_latest marks the current one.
-- Not populated yet: no call.categorized event exists, so the consumer does not write here.
CREATE TABLE IF NOT EXISTS call_categorization
(
    call_id         String,
    client_id       UInt64,
    category        LowCardinality(String),
    sub_category    LowCardinality(String),
    analysis_run_id UUID,
    is_latest       UInt8,
    date            Date
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(date)
ORDER BY (client_id, date, call_id, analysis_run_id)
