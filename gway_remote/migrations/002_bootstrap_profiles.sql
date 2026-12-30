-- #1361 draft: additive catalog, immutable historical recipe identifiers.
BEGIN IMMEDIATE;
CREATE TABLE bootstrap_profiles (
    profile TEXT NOT NULL,
    implementation TEXT NOT NULL CHECK (implementation IN ('python','rust')),
    platform TEXT NOT NULL CHECK (platform IN ('linux','windows')),
    connectivity TEXT NOT NULL CHECK (connectivity IN ('managed-wireguard','existing-wireguard')),
    recipe TEXT,
    enabled INTEGER NOT NULL CHECK (enabled IN (0,1)),
    PRIMARY KEY (profile, implementation)
);
INSERT INTO bootstrap_profiles(profile, implementation, platform, connectivity, recipe, enabled) VALUES
    ('remote-wireguard','python','linux','managed-wireguard','remote-only-v1',1),
    ('remote-only','python','linux','existing-wireguard','remote-only-existing-v1',1),
    ('remote-wireguard','rust','linux','managed-wireguard',NULL,0),
    ('remote-only','rust','linux','existing-wireguard',NULL,0),
    ('windows','python','windows','existing-wireguard','windows-user-v1',1),
    ('remote-only-v1','python','linux','managed-wireguard','remote-only-v1',0),
    ('ocpp-satellite','python','linux','managed-wireguard','ocpp-satellite-v5',0),
    ('ocpp-satellite-collector','python','linux','existing-wireguard','ocpp-satellite-collector-v2',0),
    ('ocpp-satellite-v1','python','linux','managed-wireguard','ocpp-satellite-v1',0),
    ('ocpp-satellite-v2','python','linux','managed-wireguard','ocpp-satellite-v2',0),
    ('ocpp-satellite-v3','python','linux','managed-wireguard','ocpp-satellite-v3',0),
    ('ocpp-satellite-v4','python','linux','managed-wireguard','ocpp-satellite-v4',0),
    ('ocpp-satellite-v5','python','linux','managed-wireguard','ocpp-satellite-v5',0),
    ('ocpp-satellite-collector-v1','python','linux','existing-wireguard','ocpp-satellite-collector-v1',0),
    ('ocpp-satellite-collector-v2','python','linux','existing-wireguard','ocpp-satellite-collector-v2',0);
ALTER TABLE bootstrap_sessions ADD COLUMN selected_profile TEXT;
ALTER TABLE bootstrap_sessions ADD COLUMN implementation TEXT;
ALTER TABLE bootstrap_sessions ADD COLUMN install_enrollment_id INTEGER;
ALTER TABLE bootstrap_sessions ADD COLUMN install_binding TEXT;
COMMIT;
