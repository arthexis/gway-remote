"""The one-shot provider path does not import unrelated execution backends."""
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


class NodeReceiverStartupTests(unittest.TestCase):
    def test_read_keeps_the_job_and_coordination_backends_cold(self):
        script = textwrap.dedent("""
            import json
            import sys

            from gway_remote import node_exec_protocol as receiver
            from gway_remote import mcp_installed_providers, mcp_node_providers

            receiver.require_account = lambda: None
            registration = object()
            mcp_installed_providers.discover_installed_providers = lambda: (registration,)
            trace = "a" * 32
            def read(registrations, *, provider, tool, arguments,
                     authorized_scope, invocation_id):
                assert registrations == (registration,)
                assert (provider, tool, arguments) == ("agentops", "status", {})
                assert authorized_scope == "read"
                assert invocation_id == trace
                return {"content": []}
            mcp_node_providers.provider_call = read
            response = receiver.serve_one(json.dumps({
                "operation": "provider_read", "node": "gway-001",
                "request_id": trace, "provider": "agentops", "tool": "status",
                "arguments": {},
            }).encode(), hostname="gway-001")
            assert response == {"node": "gway-001", "request_id": trace,
                                "result": {"content": []}}
            assert not {
                "sqlite3", "concurrent.futures.thread",
                "gway_remote.node_exec_worker", "gway_remote.agentops_coordination",
                "gway_remote.mcp_owner_bound_wire",
            }.intersection(sys.modules), sys.modules.keys()
        """)
        run = subprocess.run(
            [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[2],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
