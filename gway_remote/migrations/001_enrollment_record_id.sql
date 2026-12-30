-- #1359 Stage 1. A data-model migration only; the logical device name remains unique.
-- Run in the explicit migration transaction, never on normal service startup.
CREATE TABLE devices_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device TEXT NOT NULL UNIQUE,
    public_key TEXT NOT NULL UNIQUE,
    address TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
    operation_id TEXT NOT NULL
);
INSERT INTO devices_new(device, public_key, address, state, operation_id)
SELECT device, public_key, address, state, operation_id FROM devices ORDER BY device;

CREATE TABLE host_identities_new (
    device_id INT PRIMARY KEY NOT NULL REFERENCES devices_new(id),
    device TEXT NOT NULL UNIQUE,
    operation_id TEXT NOT NULL UNIQUE,
    wireguard_identity TEXT NOT NULL,
    host_public_key TEXT NOT NULL,
    enrollment_binding TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
    created_at TEXT NOT NULL,
    valid_until TEXT NOT NULL
);
INSERT INTO host_identities_new(device_id, device, operation_id, wireguard_identity,
    host_public_key, enrollment_binding, state, created_at, valid_until)
SELECT d.id, h.device, h.operation_id, h.wireguard_identity, h.host_public_key,
    h.enrollment_binding, h.state, h.created_at, h.valid_until
FROM host_identities h JOIN devices_new d ON d.device = h.device;

-- Optional table. The runner supplies the empty old table when absent and removes
-- the new empty table before commit, preserving the original optional presence.
CREATE TABLE IF NOT EXISTS execution_eligibility (
    device TEXT PRIMARY KEY REFERENCES devices(device),
    host_public_key TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);
CREATE TABLE execution_eligibility_new (
    device_id INT PRIMARY KEY NOT NULL REFERENCES devices_new(id),
    device TEXT NOT NULL UNIQUE,
    host_public_key TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);
INSERT INTO execution_eligibility_new(device_id, device, host_public_key, enabled, updated_at, updated_by)
SELECT d.id, e.device, e.host_public_key, e.enabled, e.updated_at, e.updated_by
FROM execution_eligibility e JOIN devices_new d ON d.device = e.device;

DROP TABLE execution_eligibility;
DROP TABLE host_identities;
DROP TABLE devices;
ALTER TABLE devices_new RENAME TO devices;
ALTER TABLE host_identities_new RENAME TO host_identities;
ALTER TABLE execution_eligibility_new RENAME TO execution_eligibility;
