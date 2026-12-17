"""Offline tests for the standalone satellite bootstrap.

Use shared fixtures for stable protocol data and parameterization for invalid
inputs; subprocess and HTTP are always replaced in unit tests.
"""
import base64

import pytest

from gway_remote import wireguard_satellite as satellite


KEY = base64.b64encode(bytes(range(32))).decode()
OTHER = base64.b64encode(bytes(range(1, 33))).decode()
DEVICE = "gway-004"
TOKEN = "t" * 40
ENDPOINT = "register.gelectriic.com:51820"


@pytest.fixture
def enrollment():
    return {
        "device": DEVICE,
        "public_key": KEY,
        "address": "10.90.0.4/32",
        "server_endpoint": ENDPOINT,
        "server_public_key": OTHER,
        "server_tunnel_ip": "10.90.0.1",
    }


@pytest.fixture
def root(monkeypatch):
    monkeypatch.setattr(satellite.os, "geteuid", lambda: 0)
    # No host-owned /etc/ssh key can leak into an offline test.
    monkeypatch.setattr(satellite, "_ssh_host_public_key",
                        lambda: "ssh-ed25519 " + base64.b64encode(
                            bytes((0, 0, 0, 11)) + b"ssh-ed25519" +
                            bytes((0, 0, 0, 32)) + bytes(range(32))).decode())


@pytest.fixture
def commands(monkeypatch):
    calls = []

    def run(*args, **kwargs):
        calls.append((args, kwargs))
        if args == ("wg", "genkey"):
            return "private"
        if args in (("wg", "pubkey"), ("wg", "show", "gway", "public-key")):
            return KEY
        return ""

    monkeypatch.setattr(satellite, "_run", run)
    return calls


@pytest.mark.parametrize("url", [
    "http://register.gelectriic.com/v1/enroll",
    "https://evil.test/v1/enroll",
    "https://register.gelectriic.com/v1/enroll?token=secret",
    "https://register.gelectriic.com:8443/v1/enroll",
    "https://user:pass@register.gelectriic.com/v1/enroll",
    "https://register.gelectriic.com/v1/enroll#secret",
])
def test_rejects_insecure_origin_without_network(url, monkeypatch):
    monkeypatch.setattr(satellite, "build_opener", lambda *args, **kwargs: pytest.fail("unexpected network access"))
    with pytest.raises(ValueError):
        satellite._enroll(url, DEVICE, KEY, TOKEN)


@pytest.mark.parametrize("change", [
    {"device": "gway-005"},
    {"public_key": OTHER},
    {"server_endpoint": "evil.test:51820"},
    {"address": "8.8.8.8/32"},
    {"address": "10.90.0.4/24"},
    {"server_public_key": KEY},
    {"server_tunnel_ip": "8.8.8.8"},
])
def test_rejects_mismatched_enrollment(enrollment, change):
    with pytest.raises(ValueError):
        satellite._validate({**enrollment, **change}, DEVICE, KEY, OTHER)


def test_accepts_matching_enrollment(enrollment):
    assert satellite._validate(enrollment, DEVICE, KEY, OTHER) == (
        "10.90.0.4/32", ENDPOINT, "10.90.0.1"
    )


def test_atomic_install_is_private_and_refuses_overwrite(tmp_path):
    config = tmp_path / "gway.conf"
    satellite._atomic_new(config, "first")
    assert config.read_text() == "first"
    assert config.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        satellite._atomic_new(config, "second")
    assert config.read_text() == "first"


def test_existing_config_never_reenrolls(tmp_path, monkeypatch, root, commands):
    config = tmp_path / "gway.conf"
    original = f"[Interface]\n# GWAY Remote Device = {DEVICE}\nPrivateKey = secret\n[Peer]\nPublicKey = {OTHER}\n"
    config.write_text(original)
    config.chmod(0o600)
    monkeypatch.setattr(satellite, "_enroll", lambda *args, **kwargs: pytest.fail("must not enroll"))

    result = satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config)

    assert result == {"device": DEVICE, "configured": True, "reused": True}
    assert config.read_text() == original
    assert ("systemctl", "enable", "--now", "wg-quick@gway.service") in [args for args, _ in commands]
    assert commands[-1][0] == ("wg", "show", "gway", "public-key")


def test_repair_attests_existing_legacy_tunnel_without_rewriting_config(tmp_path, monkeypatch, root, commands, enrollment):
    config = tmp_path / "gway.conf"
    original = f"[Interface]\nPrivateKey = secret\n[Peer]\nPublicKey = {OTHER}\n"
    config.write_text(original)
    config.chmod(0o600)
    seen = {}
    monkeypatch.setattr(satellite, "_ssh_host_public_key", lambda: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")

    def enroll_call(*args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        return {**enrollment, "repaired": True}

    monkeypatch.setattr(satellite, "_enroll", enroll_call)
    result = satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config,
                                 repair_host_identity=True)

    assert result == {"device": DEVICE, "configured": True, "reused": True,
                      "host_identity_repaired": True}
    assert config.read_text() == original
    assert seen["args"][:4] == (satellite.DEFAULT_URL, DEVICE, KEY, TOKEN)
    assert seen["kwargs"]["repair_host_identity"] is True
    assert "ssh_host_key" in seen["kwargs"]
    assert not any(args[0] == "wg" and args[1] == "set" for args, _ in commands)


def test_fresh_bootstrap_writes_config_and_activates(tmp_path, monkeypatch, root, commands, enrollment):
    config = tmp_path / "gway.conf"
    monkeypatch.setattr(satellite, "_enroll", lambda *args, **kwargs: enrollment)

    result = satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config)

    assert result == {"device": DEVICE, "configured": True, "reused": False}
    assert "PrivateKey = private" in config.read_text()
    assert f"PublicKey = {OTHER}" in config.read_text()
    assert config.stat().st_mode & 0o777 == 0o600
    assert commands[-2][0] == ("systemctl", "enable", "--now", "wg-quick@gway.service")
    assert commands[-1][0] == ("wg", "show", "gway", "public-key")


def test_invalid_response_does_not_install_or_activate(tmp_path, monkeypatch, root, commands, enrollment):
    config = tmp_path / "gway.conf"
    monkeypatch.setattr(satellite, "_enroll", lambda *args, **kwargs: {**enrollment, "device": "gway-005"})

    with pytest.raises(ValueError, match="identity mismatch"):
        satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config)

    assert not config.exists()
    assert not any(args[0] == "systemctl" for args, _ in commands)


def test_existing_unrelated_peer_is_preserved(tmp_path, monkeypatch, root, commands):
    config = tmp_path / "gway.conf"
    config.write_text(f"[Interface]\nPrivateKey = secret\n[Peer]\nPublicKey = {KEY}\n")
    config.chmod(0o600)
    monkeypatch.setattr(satellite, "_enroll", lambda *args, **kwargs: pytest.fail("must not enroll"))

    with pytest.raises(ValueError, match="existing tunnel differs"):
        satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config)

    assert f"PublicKey = {KEY}" in config.read_text()
    assert not any(args[0] == "systemctl" for args, _ in commands)


def test_pending_key_survives_retry(tmp_path, monkeypatch, commands):
    config = tmp_path / "gway.conf"
    private, public, current = satellite._identity(config)
    assert (private, public, current) == ("private", KEY, None)
    assert (tmp_path / "gway.conf.pending-key").stat().st_mode & 0o777 == 0o600
    commands.clear()
    private2, public2, current2 = satellite._identity(config)
    assert (private2, public2, current2) == (private, public, None)
    assert not any(args == ("wg", "genkey") for args, _ in commands)


def test_bootstrap_uses_approved_nondefault_hub_address(tmp_path, monkeypatch, root, commands, enrollment):
    config = tmp_path / "gway.conf"
    enrollment["server_tunnel_ip"] = "10.90.0.17"
    monkeypatch.setattr(satellite, "_enroll", lambda *args, **kwargs: enrollment)

    satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config)

    text = config.read_text()
    assert "AllowedIPs = 10.90.0.17/32" in text
    assert "AllowedIPs = 10.90.0.1/32" not in text
    assert "0.0.0.0/0" not in text


def test_rejects_unmanaged_config_with_matching_server_key(tmp_path, monkeypatch, root, commands):
    config = tmp_path / "gway.conf"
    config.write_text(f"[Interface]\nPrivateKey = private\n[Peer]\nPublicKey = {OTHER}\n")
    config.chmod(0o600)
    with pytest.raises(ValueError, match="existing tunnel differs"):
        satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config)
    assert not any(call[0][0] == "systemctl" for call in commands)


def test_live_interface_identity_mismatch_blocks_completion(tmp_path, monkeypatch, root, commands, enrollment):
    config = tmp_path / "gway.conf"
    monkeypatch.setattr(satellite, "_enroll", lambda *args, **kwargs: enrollment)
    original = satellite._run

    def run(*args, **kwargs):
        if args == ("wg", "show", "gway", "public-key"):
            return OTHER
        return original(*args, **kwargs)

    monkeypatch.setattr(satellite, "_run", run)
    with pytest.raises(ValueError, match="interface identity mismatch"):
        satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config)
    assert config.exists()  # fail-forward: preserve evidence for operator inspection


@pytest.mark.parametrize("changed", [False, True])
def test_full_managed_reenrollment_preserves_identity(tmp_path, monkeypatch, root, commands, enrollment, changed):
    config = tmp_path / "gway.conf"
    original = satellite._managed_config(DEVICE, "private", OTHER, "10.90.0.4/32", ENDPOINT, "10.90.0.1")
    satellite._atomic_new(config, original)
    host = satellite._ssh_host_public_key()
    monkeypatch.setattr(satellite, "_existing_ssh_host_public_key", lambda: host)
    if changed:
        enrollment["address"] = "10.90.0.8/32"
    # Simulated root is only needed for bootstrap's entry guard. The real
    # filesystem owner is the unprivileged CI runner.
    replace = satellite._replace_managed
    def replace_as_owner(*args):
        with monkeypatch.context() as patch:
            patch.setattr(satellite.os, "geteuid", satellite.os.getuid)
            return replace(*args)
    monkeypatch.setattr(satellite, "_replace_managed", replace_as_owner)
    calls = []
    def enroll(*args, **kwargs):
        calls.append((args, kwargs))
        return enrollment
    monkeypatch.setattr(satellite, "_enroll", enroll)
    result = satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config, managed_enrollment=True)
    assert result["reenrolled"]
    assert calls == [((satellite.DEFAULT_URL, DEVICE, KEY, TOKEN), {"ssh_host_key": host})]
    assert config.read_text() == satellite._managed_config(
        DEVICE, "private", OTHER, enrollment["address"], ENDPOINT, "10.90.0.1")
    assert not any(args == ("wg", "genkey") for args, _ in commands)
    assert config.stat().st_mode & 0o777 == 0o600


def test_managed_reenrollment_rejects_noncanonical_config(tmp_path, monkeypatch, root, commands):
    config = tmp_path / "gway.conf"
    original = satellite._managed_config(DEVICE, "private", OTHER, "10.90.0.4/32", ENDPOINT, "10.90.0.1")
    original += "PostUp = unexpected\n"
    satellite._atomic_new(config, original)
    monkeypatch.setattr(satellite, "_enroll", lambda *a, **k: pytest.fail("unexpected enrollment"))
    with pytest.raises(ValueError, match="existing tunnel differs"):
        satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config, managed_enrollment=True)
    assert config.read_text() == original


def test_managed_reenrollment_rolls_back_on_enable_failure(tmp_path, monkeypatch, root, commands, enrollment):
    import subprocess
    config = tmp_path / "gway.conf"
    original = satellite._managed_config(DEVICE, "private", OTHER, "10.90.0.4/32", ENDPOINT, "10.90.0.1")
    satellite._atomic_new(config, original)
    monkeypatch.setattr(satellite, "_existing_ssh_host_public_key", satellite._ssh_host_public_key)
    enrollment["address"] = "10.90.0.8/32"
    monkeypatch.setattr(satellite, "_enroll", lambda *args, **kwargs: enrollment)
    replace = satellite._replace_managed

    def replace_as_owner(*args):
        with monkeypatch.context() as patch:
            patch.setattr(satellite.os, "geteuid", satellite.os.getuid)
            return replace(*args)

    monkeypatch.setattr(satellite, "_replace_managed", replace_as_owner)
    run = satellite._run

    def fail_enable(*args, **kwargs):
        if args == ("systemctl", "enable", "--now", "wg-quick@gway.service"):
            raise subprocess.CalledProcessError(1, args)
        return run(*args, **kwargs)

    monkeypatch.setattr(satellite, "_run", fail_enable)
    with pytest.raises(subprocess.CalledProcessError):
        satellite.bootstrap(DEVICE, OTHER, TOKEN, config=config, managed_enrollment=True)
    assert config.read_text() == original
    assert [args for args, _ in commands].count(("systemctl", "restart", "wg-quick@gway.service")) == 2
