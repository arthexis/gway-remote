"""Verify the isolated Rust observer without invoking a real unit manager."""
import hashlib
import json
import unittest
from unittest.mock import patch

from gway_remote import deployment_progress as progress
from gway_remote import quality_rust_status as status


class RustQualityStatusTests(unittest.TestCase):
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
