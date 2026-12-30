-- Frozen Watchtower schema at 1fcf63001d9e90bec66972c1f8acbddd9c05d0cd.
CREATE TABLE IF NOT EXISTS invitations (
    id TEXT PRIMARY KEY,
    device TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    revoked_at TEXT,
    purpose TEXT NOT NULL DEFAULT 'enroll' CHECK(purpose IN ('enroll','host_identity_repair')),
    replace_authorized INTEGER NOT NULL DEFAULT 0 CHECK(replace_authorized IN (0,1))
);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_invitation
    ON invitations(device) WHERE consumed_at IS NULL AND revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS bootstrap_sessions (
    id TEXT PRIMARY KEY,
    session_hash TEXT NOT NULL UNIQUE,
    invitation_id TEXT NOT NULL REFERENCES invitations(id),
    device TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    revoked_at TEXT,
    profile TEXT,
    installer_revision TEXT,
    client_sha256 TEXT,
    windows_public_key TEXT,
    runtime_verified_at TEXT,
    runtime_binding TEXT,
    transport_verified_at TEXT
);
CREATE TABLE IF NOT EXISTS devices (
    device TEXT PRIMARY KEY,
    public_key TEXT NOT NULL UNIQUE,
    address TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
    operation_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS host_identities (
    device TEXT PRIMARY KEY REFERENCES devices(device),
    operation_id TEXT NOT NULL UNIQUE,
    wireguard_identity TEXT NOT NULL,
    host_public_key TEXT NOT NULL,
    enrollment_binding TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
    created_at TEXT NOT NULL,
    valid_until TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS host_identity_rotations (
    id TEXT PRIMARY KEY,
    device TEXT NOT NULL,
    wireguard_identity TEXT NOT NULL,
    previous_host_public_key TEXT NOT NULL,
    next_host_public_key TEXT NOT NULL,
    authorization_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('committed','revoked'))
);
CREATE TABLE IF NOT EXISTS provisioning_resets (
    id TEXT PRIMARY KEY,
    device TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','completed')),
    prior_state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_reset
    ON provisioning_resets(device) WHERE state='pending';
CREATE TABLE IF NOT EXISTS operations (
    id TEXT PRIMARY KEY,
    device TEXT NOT NULL,
    public_key TEXT NOT NULL,
    address TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('reserved','config_written','runtime_applied','committed','rolled_back','failed')),
    backup_path TEXT,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- Optional eligibility
CREATE TABLE IF NOT EXISTS execution_eligibility (
    device TEXT PRIMARY KEY REFERENCES devices(device),
    host_public_key TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);
