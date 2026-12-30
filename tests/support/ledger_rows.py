"""Synthetic consumer rows for the two #1359 schema revisions only."""


def _identity(db, table, device):
    # Keep the same fixture runnable on both sides of maintenance. Never
    # recover from failed inserts or silently accept a partially migrated DB.
    parent = [r[1] for r in db.execute("PRAGMA table_info(devices)") if r[5]]
    child = [r[1] for r in db.execute(f"PRAGMA table_info({table})") if r[5]]
    if (parent, child) == (["device"], ["device"]):
        return "device", (device,)
    if (parent, child) != (["id"], ["device_id"]):
        raise AssertionError(f"unexpected primary keys: {parent}, {child}")
    (record_id,) = db.execute("SELECT id FROM devices WHERE device=?", (device,)).fetchone()
    return "device_id,device", (record_id, device)


def host_row(db, values):
    device, *fields = values
    names, keys = _identity(db, "host_identities", device)
    params = (*keys, "host-" + device, *fields)
    db.execute(f"INSERT INTO host_identities({names},operation_id,wireguard_identity,"
               "host_public_key,enrollment_binding,state,created_at,valid_until) "
               f"VALUES ({','.join('?' for _ in params)})", params)


def hold_row(db, device, host, stamp, operator):
    names, keys = _identity(db, "execution_eligibility", device)
    params = (*keys, host, 0, stamp, operator)
    db.execute(f"INSERT INTO execution_eligibility({names},host_public_key,enabled,updated_at,updated_by) "
               f"VALUES ({','.join('?' for _ in params)})", params)
