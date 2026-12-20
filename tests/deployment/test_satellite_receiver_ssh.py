"""Receiver SSH route is limited to the approved operation and existing key."""
import base64
import hashlib
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dispatcher = load("receiver_dispatch", "satellite-receiver-ssh-dispatch.py")
provision = load("receiver_provision", "provision-satellite-receiver-ssh.py")
REV = "a" * 40
CONNECTION = "10.90.0.1 1024 10.90.0.5 22"


class ReceiverSshTests(unittest.TestCase):
    def test_exact_requests_only(self):
        for phase in ("node-plan", "node-apply"):
            command = f"gway-receiver-profile {phase} gway-005 {REV}"
            self.assertEqual(dispatcher.parse_request(command, CONNECTION, "gway-005"),
                             (phase, "gway-005", REV))
        for command in ("true", "", "bash", f"gway-receiver-profile gateway-apply gway-005 {REV}",
                        f"gway-receiver-profile node-plan gway-002 {REV}",
                        f"gway-receiver-profile node-plan gway-005 {REV}; id",
                        f"gway-receiver-profile node-plan gway-005 {REV}\n",
                        f"gway-receiver-profile node-plan gway-005 {REV.upper()}"):
            with self.subTest(command=command), self.assertRaises(PermissionError):
                dispatcher.parse_request(command, CONNECTION, "gway-005")

    def test_wrong_origin_destination_or_hostname(self):
        command = f"gway-receiver-profile node-plan gway-005 {REV}"
        for connection, hostname in (("10.90.0.9 1024 10.90.0.5 22", "gway-005"),
                                     ("10.90.0.1 1024 10.90.0.4 22", "gway-005"),
                                     (CONNECTION, "gway-002"), ("", "gway-005")):
            with self.assertRaises(PermissionError):
                dispatcher.parse_request(command, connection, hostname)

    def test_binding_preserves_old_keys_and_is_idempotent(self):
        raw = b"\0\0\0\x0bssh-ed25519\0\0\0 " + b"x" * 32
        blob = base64.b64encode(raw).decode()
        fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
        line = provision.binding(blob, fingerprint)
        self.assertIn(b'from="10.90.0.1",restrict,command=', line)
        with self.assertRaises(ValueError):
            provision.binding(blob, "SHA256:wrong")
        old = b"ssh-ed25519 another-existing-key owner"
        new = provision.updated_keys(old, None, blob, line)
        self.assertEqual(new, old + b"\n" + line + b"\n")
        self.assertEqual(provision.updated_keys(new, None, blob, line), new)
        for first, second in ((b"ssh-ed25519 " + blob.encode(), None),
                              (new + line + b"\n", None), (new, line)):
            with self.assertRaises(PermissionError):
                provision.updated_keys(first, second, blob, line)

    def test_workflow_denies_shell_before_fixed_request(self):
        workflow = (ROOT / ".github/workflows/satellite-runtime-profile.yml").read_text()
        self.assertIn("GWAY_RECEIVER_COMMAND_DENIED", workflow)
        self.assertIn('"$rc" == 126', workflow)
        self.assertIn('"gway-receiver-profile $PHASE $NODE $REVISION" </dev/null', workflow)
        self.assertNotIn("sudo -n /bin/bash -s", workflow)


if __name__ == "__main__":
    unittest.main()
