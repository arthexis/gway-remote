-- #1368: exact pre-Windows enrollment source, only inside release transaction.
ALTER TABLE bootstrap_sessions ADD COLUMN windows_public_key TEXT;
