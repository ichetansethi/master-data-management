-- Snapshot of the lead's lead_attributes at call time, so reports need no Postgres join.
ALTER TABLE call_core ADD COLUMN IF NOT EXISTS lead_attributes JSON
