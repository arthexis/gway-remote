"""Frozen pre-maintenance inputs and postconditions for the versioned SQL."""
from collections import Counter
from pathlib import Path


def legacy_fixture(db, *, policy):
    schema = Path(__file__).with_name("ledger_legacy_1359.sql").read_text()
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(schema if policy else schema.split("-- Optional eligibility")[0])
    for n, state in [(9, "active"), (2, "active"), (5, "revoked")]:
        label, key, ip = f"gway-90{n}", f"wg-{n}", f"192.0.2.{n}/32"
        db.execute("INSERT INTO operations(id,device,public_key,address,token_hash,state,created_at,updated_at) "
                   "VALUES (?,?,?,?,?,'committed','2000','2000')", (str(n), label, key, ip, f"inert-{n}"))
        db.execute("INSERT INTO devices VALUES (?,?,?,?,?)", (label, key, ip, state, str(n)))
        if n != 2:
            db.execute("INSERT INTO host_identities VALUES (?,?,?,?,?,?,?,?)",
                       (label, str(n), key, f"host-{n}", f"binding-{n}", state,
                        "2000-01-01T00:00:00+00:00", "2099-01-01T00:00:00+00:00"))
    if policy:
        db.execute("INSERT INTO execution_eligibility VALUES ('gway-902','',0,'2000','fixture')")
    db.execute("INSERT INTO provisioning_resets VALUES ('past','gway-909','completed','{}','1998','1999')")
    db.execute("INSERT INTO host_identity_rotations VALUES "
               "('old','gway-909','unattributed','before','after','historical','1999','committed')")
    db.commit()


def projection(db):
    result = {}
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        columns = tuple(r[1] for r in db.execute(f'PRAGMA table_info("{table}")'))
        rows = Counter(tuple(r) for r in db.execute(f'SELECT * FROM "{table}"'))
        result[table] = (columns, rows)
    return result


def assert_migrated(case, db, before):
    """Run after explicit maintenance and again after retry, comparing returned IDs."""
    case.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
    case.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
    case.assertEqual("execution_eligibility" in projection(db), "execution_eligibility" in before)
    for table, (columns, rows) in before.items():
        selected = ",".join(f'"{c}"' for c in columns)
        actual = db.execute(f'SELECT {selected} FROM "{table}"')
        case.assertEqual(Counter(tuple(r) for r in actual), rows, table)
    ids = dict(db.execute("SELECT device,id FROM devices"))
    case.assertEqual(len(set(ids.values())), sum(before["devices"][1].values()))
    case.assertTrue(all(type(value) is int for value in ids.values()))
    for table in ("devices", "host_identities", "execution_eligibility"):
        if table not in before:
            continue
        columns = list(db.execute(f"PRAGMA table_info({table})"))
        pk = "id" if table == "devices" else "device_id"
        case.assertEqual([r[1] for r in columns if r[5]], [pk])
        case.assertTrue(next(r[3] for r in columns if r[1] == "device"))
        unique = [tuple(col[2] for col in db.execute(f'PRAGMA index_info("{idx[1]}")'))
                  for idx in db.execute(f"PRAGMA index_list({table})") if idx[2] and not idx[4]]
        case.assertIn(("device",), unique, table)
        if table != "devices":
            case.assertTrue(next(r[3] for r in columns if r[1] == pk))
            refs = [tuple(r[2:5]) for r in db.execute(f"PRAGMA foreign_key_list({table})")]
            case.assertIn(("devices", "device_id", "id"), refs)
            for label, record in db.execute(f"SELECT device,device_id FROM {table}"):
                case.assertEqual(record, ids[label], table)
    return ids
