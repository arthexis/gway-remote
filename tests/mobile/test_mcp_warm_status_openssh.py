"""Verify real mux-only calls against an isolated loopback OpenSSH instance."""
from tests.support.integration_mode import ci_integration
import base64
import hashlib
from pathlib import Path
import os
import pwd
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

from gway_remote.mcp_warm_status_ssh import _Pool
from gway_remote.watchtower_exec_transport import PinnedNode


class OpenSSHStatusSmokeTests(unittest.TestCase):
    @ci_integration
    def test_two_status_channels_use_one_real_master(self):
        sshd = shutil.which("sshd") or "/usr/sbin/sshd"
        if not Path(sshd).is_file() or not shutil.which("ssh-keygen"):
            self.skipTest("OpenSSH client/server fixture unavailable")
        if os.getuid() == 0:
            self.skipTest("loopback OpenSSH fixture runs only without privileges")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            try:
                with socket.socket(socket.AF_UNIX) as unix_socket:
                    unix_socket.bind(str(p / "unix"))
            except PermissionError:
                self.skipTest("sandbox denies local Unix sockets")
            for name in ("host", "client"):
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "",
                                "-f", str(p / name)], check=True, timeout=4)
            # Reserve a nonprivileged port for the disposable listener.
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            account = pwd.getpwuid(os.geteuid()).pw_name
            config = p / "sshd_config"
            config.write_text(
                f"Port {port}\nListenAddress 127.0.0.1\nHostKey {p / 'host'}\n"
                f"PidFile {p / 'sshd.pid'}\nAuthorizedKeysFile {p / 'client.pub'}\n"
                "StrictModes no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
                "UsePAM no\nDisableForwarding yes\nForceCommand /bin/cat\nLogLevel ERROR\n"
            )
            known = p / "known"
            pub = (p / "host.pub").read_text()
            known.write_text("gway-001 " + pub)
            known.chmod(0o600)
            fingerprint = hashlib.sha256(base64.b64decode(pub.split()[1])).hexdigest()
            node = PinnedNode("gway-001", "10.0.0.1", "gway-001", known,
                              p / "client", fingerprint, account)
            server = subprocess.Popen([sshd, "-D", "-e", "-f", str(config)],
                                      stderr=subprocess.PIPE)
            pool = _Pool()
            try:
                for _ in range(75):
                    if server.poll() is not None:
                        self.fail(server.stderr.read().decode())
                    with socket.socket() as connection:
                        if connection.connect_ex(("127.0.0.1", port)) == 0:
                            break
                    time.sleep(.02)
                else:
                    self.fail("isolated OpenSSH listener did not start")
                argv = [
                    "ssh", "-F", "/dev/null", "-T", "-p", str(port),
                    "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                    "-o", "IdentitiesOnly=yes", "-o", "ProxyCommand=none",
                    "-o", "ConnectTimeout=2", "-o", "HostKeyAlias=gway-001",
                    "-o", "UserKnownHostsFile=" + str(known), "-i", str(p / "client"),
                    "-l", account, "127.0.0.1", "gway-exec-protocol-v1",
                ]
                def run(payload):
                    return pool.run(node, argv, subprocess.run, input=payload,
                                    capture_output=True, check=True, timeout=6).stdout

                self.assertEqual(run(b"first"), b"first")
                master = pool.master
                self.assertIsNotNone(master)
                self.assertEqual(run(b"second"), b"second")
                self.assertIs(pool.master, master)
                self.assertTrue(master.control("check"))
                self.assertTrue(master.control("stop"))
                self.assertEqual(run(b"third"), b"third")
                self.assertIsNot(pool.master, master)
            finally:
                pool._retire(pool.master)
                if server.poll() is None:
                    server.terminate()
                server.communicate(timeout=4)
