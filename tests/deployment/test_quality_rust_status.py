"""Verify the isolated Rust observer without invoking a real unit manager."""
from tests.support.integration_mode import ci_integration
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from gway_remote import deployment_progress as progress
from gway_remote import quality_rust_status as status


class RustQualityStatusTests(unittest.TestCase):
    def test_listener_requires_pinned_key_exchange(self):
        blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))
        pin = base64.b64encode(blob).decode("ascii")
        endpoint = {"address": "10.254.99.7", "port": 24004, "host_key": pin}

        def handshake(args, **kwargs):
            self.assertIn("-oStrictHostKeyChecking=yes", args)
            self.assertIn("-oPreferredAuthentications=none", args)
            self.assertIn("-oIdentityFile=none", args)
            self.assertIn("-oHostKeyAlias=gway-rust-pilot", args)
            self.assertIn(f"-oKnownHostsCommand=/usr/bin/echo gway-rust-pilot ssh-ed25519 {pin}", args)
            return subprocess.CompletedProcess(args, 255, stderr=diagnostic)

        with patch.object(status.subprocess, "run", side_effect=handshake) as run:
            diagnostic = b"debug1: Remote protocol version 2.0, remote software version foreign"
            self.assertFalse(status._listener_ready(endpoint))
            diagnostic = b"Host key verification failed.\n"
            self.assertFalse(status._listener_ready(endpoint))
            diagnostic = b"debug1: SSH2_MSG_NEWKEYS received\n"
            self.assertTrue(status._listener_ready(endpoint))
            self.assertFalse(status._listener_ready(endpoint | {"host_key": "bad"}))
            self.assertEqual(run.call_count, 3)

    @ci_integration
    @unittest.skipUnless(os.environ.get("GWAY_TEST_PILOT_OPENSSH") == "1",
                         "requires the disposable CI OpenSSH fixture")
    def test_real_openssh_accepts_only_the_pinned_listener(self):
        with tempfile.TemporaryDirectory() as temporary:
            def generate(name):
                path = Path(temporary) / name
                subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519",
                                "-N", "", "-f", str(path)], check=True)
                return path, path.with_suffix(".pub").read_text().split()[1]

            host_key, pin = generate("listener")
            _, foreign_pin = generate("foreign")
            address = "127.0.0.1"
            with socket.socket() as reservation:
                reservation.bind((address, 0))
                port = reservation.getsockname()[1]
            config = Path(temporary) / "sshd_config"
            config.write_text(
                f"ListenAddress {address}\nPort {port}\nHostKey {host_key}\n"
                f"PidFile {temporary}/sshd.pid\n"
                "PasswordAuthentication no\nKbdInteractiveAuthentication no\n"
                "PubkeyAuthentication yes\nAuthenticationMethods publickey\n"
            )
            server = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", str(config)],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                for _ in range(60):
                    if server.poll() is not None:
                        self.fail(server.stderr.read().decode("utf-8", "replace"))
                    try:
                        with socket.create_connection((address, port), timeout=0.1):
                            break
                    except OSError:
                        time.sleep(0.05)
                else:
                    self.fail("isolated SSH server never started")

                endpoint = {"address": address, "port": port, "host_key": pin}
                diagnostics = []
                run = subprocess.run

                def capture(*args, **kwargs):
                    peer = run(*args, **kwargs)
                    diagnostics.append(peer.stderr.decode("utf-8", "replace"))
                    return peer

                with (patch.object(status, "_PILOT_NETWORK", ipaddress.IPv4Network("127.0.0.0/8")),
                      patch.object(status.subprocess, "run", side_effect=capture)):
                    self.assertTrue(status._listener_ready(endpoint), "\n".join(diagnostics))
                    self.assertFalse(status._listener_ready(endpoint | {"host_key": foreign_pin}))
            finally:
                server.terminate()
                server.communicate(timeout=5)

    def test_reads_exact_bytes_and_stable_incarnations(self):
        data = {path: name.encode() for name, path in status.FILES.items()}
        invocations = {unit: {"pid": idx + 3, "invocation": f"{idx + 1:032x}"}
                       for idx, unit in enumerate(status.UNITS)}
        data[status.EVIDENCE] = json.dumps({
            "revision": "b" * 40,
            "files": {name: hashlib.sha256(data[path]).hexdigest()
                      for name, path in status.FILES.items()},
            "units": invocations,
            "listener": {"address": "10.254.99.7", "port": 24004},
        }).encode()
        with (patch.object(status.socket, "gethostname", return_value="gway-004"),
              patch.object(status, "_read", side_effect=lambda path, _: data[path]),
              patch.object(status, "_sample", side_effect=invocations.get),
              patch.object(status, "_listener_ready", return_value=True),
              patch.object(status, "_broker_socket_ready", return_value=True)):
            self.assertEqual(progress.installed("gway_remote_rust"), "b" * 40)
            self.assertTrue(progress.observe("gway_remote_rust", "a" * 40)["health"])
            with patch.object(status, "_listener_ready", return_value=False):
                self.assertEqual(status.observe(), ("b" * 40, False))
            with patch.object(status, "_broker_socket_ready", return_value=False):
                self.assertEqual(status.observe(), ("b" * 40, False))
            with patch.object(status, "_sample", side_effect=[
                invocations[status.UNITS[0]], invocations[status.UNITS[1]],
                None, invocations[status.UNITS[1]],
            ]):
                self.assertEqual(status.observe(), ("b" * 40, False))
            data[next(iter(status.FILES.values()))] = b"foreign binary"
            self.assertEqual(status.observe(), (None, None))

    def test_other_nodes_do_not_read_pilot_state(self):
        with (patch.object(status.socket, "gethostname", return_value="gway-001"),
              patch.object(status, "_read") as read):
            self.assertEqual(status.observe(), (None, None))
            read.assert_not_called()
