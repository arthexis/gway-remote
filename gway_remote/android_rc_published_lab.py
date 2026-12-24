"""Owner-only use of the exact current public APK on the existing 001 USB lab."""
import hashlib
import json
import os
import stat
import sys

from gway_remote.android_release_candidate import HEX, SHA, PACKAGE, _private_artifact_dir, require


def validate_revision(candidate, revision, gate):
    """The published source may predate the lab workflow, not the app it exercises."""
    require(isinstance(revision, str) and SHA.fullmatch(revision), "invalid_lab_revision")
    require(gate.api("branches/main")["commit"]["sha"] == revision, "candidate_superseded")
    if revision == candidate.source_sha:
        return
    compared = gate.api(f"compare/{candidate.source_sha}...{revision}")
    require(compared.get("status") == "ahead"
            and (compared.get("merge_base_commit") or {}).get("sha") == candidate.source_sha,
            "published_source_not_ancestor")

    def android_tree(tree):
        rows = gate.api(f"git/trees/{tree}")
        require(rows.get("truncated") is False, "release_tree_incomplete")
        matches = [r.get("sha") for r in rows.get("tree", []) if
                   r.get("path") == "android" and r.get("type") == "tree"]
        require(len(matches) == 1 and SHA.fullmatch(matches[0] or ""), "android_tree_unknown")
        return matches[0]

    current_tree = gate.api(f"git/commits/{revision}")["tree"]["sha"]
    require(android_tree(candidate.source_tree) == android_tree(current_tree),
            "android_since_publication_changed")


def upgrade_needed(artifact, before):
    version = before.get("version_code")
    require(before.get("package") == PACKAGE
            and before.get("certificate_sha256") == artifact.certificate_sha256
            and type(version) is int and version > 0
            and HEX.fullmatch(before.get("apk_sha256") or ""), "installed_identity_unknown")
    target = artifact.candidate.version_code
    require(version <= target, "published_lab_downgrade_forbidden")
    if version == target:
        require(before["apk_sha256"] == artifact.apk_sha256, "same_version_different_apk")
        return False
    return True


def reserve_install(state, artifact, run_id):
    """Commit a one-use intent independently of the immutable promotion ledger."""
    name = "published-lab-" + artifact.candidate.candidate_id + ".json"
    directory = os.open(state, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
        except FileExistsError as exc:
            raise ValueError("published_lab_prior_attempt_reconcile_installed_apk") from exc
        with os.fdopen(fd, "w") as receipt:
            json.dump({"run_id": run_id, "apk_sha256": artifact.apk_sha256}, receipt)
            receipt.flush()
            os.fsync(receipt.fileno())
        os.fsync(directory)
    finally:
        os.close(directory)


def installer(root, revision, gate):
    from gway_remote import android_canary_install as usb
    from gway_remote.android_canary_certificate import certificate_sha256, installed_evidence
    from gway_remote.android_rc_acceptance import verify_installed
    from gway_remote.android_rc_promotion import verify_release_asset

    state = _private_artifact_dir(root)

    def install(artifact, device, serial, run_id):
        candidate = artifact.candidate
        validate_revision(candidate, revision, gate)
        release = gate.api("releases/latest")
        verify_release_asset(artifact, release, draft=False, acceptance_run=None,
                             review_sign_run=artifact.signing_run_id)
        before = installed_evidence(PACKAGE)
        if not upgrade_needed(artifact, before):
            verify_installed(artifact, before)
            return "already_exact"

        directory = _private_artifact_dir(state / "artifacts")
        apk = directory / (candidate.candidate_id + ".apk")
        info = apk.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and info.st_mode & 0o077 == 0 and info.st_nlink == 1
                and 10000 < info.st_size < 104857600, "invalid_local_candidate")
        require(hashlib.sha256(apk.read_bytes()).hexdigest() == artifact.apk_sha256
                and certificate_sha256(apk) == artifact.certificate_sha256, "local_candidate_mismatch")
        device.wake_if_needed(serial=serial)
        screen = device.screen_state(serial)
        require(screen.get("screen_on") is True and screen.get("locked") is False
                and usb.authorized_usb(usb.run_command) == serial, "device_locked_or_unknown")
        validate_revision(candidate, revision, gate)
        require(gate.api("releases/latest").get("id") == release.get("id")
                and installed_evidence(PACKAGE) == before, "published_lab_preflight_moved")
        reserve_install(state, artifact, run_id)
        result = usb.run_command(["/usr/bin/adb", "-s", serial, "install", "-r", str(apk)], 100)
        require(usb.adb_install_succeeded(result), "published_lab_install_unconfirmed_no_reset")
        require(device.serial() == serial, "usb_identity_changed")
        verify_installed(artifact, installed_evidence(PACKAGE))
        print("Published APK installed and verified; starting read-only navigation.", file=sys.stderr)
        return "incremental_update"

    return install
