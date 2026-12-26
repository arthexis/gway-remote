"""Run with the Box #144 test directory on PYTHONPATH, as a disposable user."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support.legacy_box import box_rehearsal as r
from tests.core.test_box_rehearsal import Rehearsal


def main():
    from test_live_capture import LiveCapture, installed
    system = installed.coordinator.system
    for mode in ("manual", "scheduled"):
        live = LiveCapture("test_" + mode)
        owner = Rehearsal("test_success")
        try:
            live.setUp()
            live.prepare(mode)
            case = live.case
            case.bundle["provider_components"].update(
                {"group-adapters": r.sha(case.provider), "site": r.sha(case.provider)})
            for key in case.bundle["provider_components"]:
                case.bundle["provider_components"][key] = r.sha(case.provider)
            case.refresh()
            envelope = dict(schema_version=3, template=case.bundle, modes=[mode],
                            legacy_dispatch_sha256="c"*64, services={})
            raw = json.dumps(envelope).encode()
            data = {r.ROOT / "dispatch.json": raw, r.ROOT / "policy.json": live.raw,
                    installed.PROVIDER: case.provider}
            manifest = dict(node="gway-001", boot=r.boot(), selection=live.f.review["selection_sha256"],
                            policy=r.sha(live.raw), dispatch=r.sha(raw))
            owner.setUp()
            state = owner.case.state
            paths = [state / ("package" + str(i)) for i in range(4)]
            for path in paths:
                path.touch(mode=0o600)
            with patch.object(r.os, "uname", return_value=SimpleNamespace(nodename="gway-001")), \
                    patch.object(installed, "_read", return_value=case.provider), \
                    patch.object(r, "protected", side_effect=lambda path, **kw: data[path]), \
                    system._hold_package_locks(paths, uid=os.geteuid(), safe_parent=lambda *_: None,
                                               observe_locks=lambda: Path("/proc/locks").read_text()) as held:
                review, plan = r.project(installed, manifest)
                owner.case.review, owner.case.plan = review, plan
                spec = owner.spec
                spec.update(node=review["box_id"], selection=manifest["selection"], policy=manifest["policy"])
                writers = spec["writers"]
                spec["writers"] = [writers[0], *writers[-2:]] + [
                    dict(writers[1], operation="mutate:" + name, resource=name, kind="mutate")
                    for group in plan["groups"].values() for name in group["members"]]

                def verify():
                    held.recheck()
                    owner.assertEqual(r.project(installed, manifest), (review, plan))
                    return spec["writers"]

                owner.pair(verify)
                owner.free()
                data[r.ROOT / "policy.json"] += b" "
                with owner.assertRaises(ValueError):
                    owner.pair(verify)
                owner.free()
                owner.assertFalse(case.calls)
                print(mode, "rehearsal, package hold, policy change and cleanup passed")
        finally:
            owner.doCleanups()
            live.doCleanups()


if __name__ == "__main__":
    main()
