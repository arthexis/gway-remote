"""Offline guards for the bounded owner-operated benchmark."""
import ast
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock

from gway_remote.mcp_provider_transport import ProviderTransport
from gway_remote.android_path_timing import paired_status_phases

ROOT = Path(__file__).resolve().parents[2]


class WatchtowerRoutingWindowTests(unittest.TestCase):
    def test_exact_owner_manual_trigger_and_cleanup(self):
        workflow = (ROOT / ".github/workflows/watchtower-routing-window.yml").read_text()
        shell = ROOT / "scripts/watchtower-routing-window.sh"
        subprocess.run(["sh", "-n", shell], check=True)
        content = shell.read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("github.actor == 'arthexis'", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertNotIn("secrets.", workflow)
        self.assertIn("if: always()", workflow)
        self.assertIn("StrictHostKeyChecking=yes", workflow)
        self.assertIn("readlink /opt/gway-mcp/current", content)
        self.assertLess(content.index("--on-active=180s"),
                        content.index("tee \"$dropin\""))
        self.assertIn('grep -Fxq "$marker"', content)
        self.assertIn('systemctl restart "$unit"', content)

    def test_https_pilot_requires_client_cert_and_fixed_read(self):
        import contextlib
        import http.client
        import ssl
        import tempfile
        import threading
        from unittest.mock import patch

        shell = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        code = shell.split("<<'PY_HTTPS_PILOT'\n", 1)[1].split("\nPY_HTTPS_PILOT\n", 1)[0]
        compile(code, "HTTPS pilot", "exec")
        definition = code.split("try:\n    ip, peer = private_endpoints()", 1)[0]
        ns = {}
        with patch.object(sys, "argv", ["pilot", "a" * 40]), patch.object(sys, "path", list(sys.path)):
            exec(compile(definition, "HTTPS pilot fixtures", "exec"), ns)
        compile(ns["REMOTE"], "Watchtower HTTPS pilot", "exec")
        with self.assertRaises(ValueError):
            ns["private_v4"]("8.8.8.8")
        self.assertEqual(ns["private_v4"]("10.8.0.2"), "10.8.0.2")
        provider = Mock(return_value={"content": [{"type": "text", "text": '{"active":false}'}]})
        ns["provider_call"] = provider
        ns["discover_installed_providers"] = lambda: ()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            ns["create_certificates"](path, "127.0.0.1")
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(path / "server.pem", path / "server.key")
            tls.load_verify_locations(path / "ca.pem")
            tls.verify_mode = ssl.CERT_REQUIRED
            with ns["PilotServer"](("127.0.0.1", 0), ns["Handler"]) as server:
                server.peer, server.tls = "127.0.0.1", tls
                server.slots, server.guard, server.remaining = threading.BoundedSemaphore(8), threading.Lock(), 2
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                client_tls = ssl.create_default_context(cafile=str(path / "ca.pem"))
                try:
                    with contextlib.closing(http.client.HTTPSConnection("127.0.0.1", server.server_port,
                                                                         timeout=2, context=client_tls)) as conn:
                        with self.assertRaises((ssl.SSLError, ConnectionResetError, BrokenPipeError)):
                            conn.request("GET", "/agentops/status")
                            conn.getresponse()
                    provider.assert_not_called()
                    client_tls.load_cert_chain(path / "client.pem", path / "client.key")
                    with contextlib.closing(http.client.HTTPSConnection("127.0.0.1", server.server_port,
                                                                         timeout=2, context=client_tls)) as conn:
                        conn.request("POST", "/agentops/status")
                        rejected = conn.getresponse()
                        self.assertEqual(rejected.status, 501)
                        rejected.read()
                        provider.assert_not_called()
                        conn.connect()
                        socket = conn.sock
                        conn.request("GET", "/agentops/status")
                        result = conn.getresponse()
                        self.assertEqual(result.status, 200)
                        self.assertIs(conn.sock, socket)
                        self.assertEqual(json.loads(result.read()), provider.return_value)
                    provider.assert_called_once_with((), provider="agentops", tool="status",
                                                       arguments={}, authorized_scope="read")
                finally:
                    server.shutdown()
                    worker.join(timeout=2)

    def test_outbound_canary_reuses_fixed_owner_workflow_and_installed_channel(self):
        workflow = (ROOT / ".github/workflows/watchtower-routing-window.yml").read_text()
        shell = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        code = shell.split("<<'PY_HTTPS_PILOT'\n", 1)[1].split("\nPY_HTTPS_PILOT\n", 1)[0]
        parsed = ast.parse(code)
        constants = {node.targets[0].id: ast.literal_eval(node.value)
                     for node in parsed.body if isinstance(node, ast.Assign)
                     and isinstance(node.targets[0], ast.Name) and node.targets[0].id in ("REMOTE", "OUTBOUND")}
        common = constants["REMOTE"].split('stage = "client_certificates"', 1)[0]
        compile(common + constants["OUTBOUND"], "bounded Watchtower canary", "exec")
        self.assertIn("outbound_https_canary", workflow)
        self.assertIn("outbound_canary_local", workflow)
        self.assertIn("channel.make_listener((bind, 0)", constants["OUTBOUND"])
        self.assertIn("address[0] == ip", constants["OUTBOUND"])
        self.assertIn("signal.alarm(128)", constants["OUTBOUND"])
        self.assertIn("except channel.NotDispatched", constants["OUTBOUND"])
        self.assertIn("worker_session(conn)", code)
        self.assertNotIn("systemctl", code)

    def test_ssh_compare_uses_fixed_paired_reads_without_restarting(self):
        shell = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        mode = shell.split('if [ "$mode" = ssh_compare ]; then', 1)[1].split('if [ "$mode" = start ] ||', 1)[0]
        probe = mode.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        compile(probe, "read-only benchmark", "exec")
        self.assertIn('"operation": "provider_read"', probe)
        self.assertIn('for i in range(4)', probe)
        self.assertIn('"-O", "check"', probe)
        self.assertNotIn("systemctl restart", mode)
        self.assertNotIn("RequestLedger", probe)
        self.assertIn("time.sleep(16)", probe)
        self.assertIn('"reconnect_after_idle"', probe)

    def test_fresh_ssh_measures_phases_without_logging_raw_trace(self):
        import os
        import re
        import selectors
        import time
        shell = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        probe = shell.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        func = next(n for n in ast.parse(probe).body
                    if isinstance(n, ast.FunctionDef) and n.name == "timed_ssh")
        ns = dict(os=os, re=re, selectors=selectors, time=time, subprocess=subprocess, phase_samples=[],
                  paired_status_phases=paired_status_phases)
        exec(compile(ast.Module(body=[func], type_ignores=[]), "timing fixture", "exec"), ns)
        fake = ("import sys,time;"
                "sys.stdin.buffer.read();"
                "print('debug1: Connection established.',file=sys.stderr,flush=True);"
                "time.sleep(.02);"
                "print('debug1: Authentication succeeded (publickey).',file=sys.stderr,flush=True);"
                "time.sleep(.03);"
                "print('debug2: channel 0: send open',file=sys.stderr,flush=True);"
                "print('debug2: channel 1: open confirm rwindow 0 rmax 32768',file=sys.stderr,flush=True);"
                "time.sleep(.02);"
                "print('debug2: channel 0: open confirm rwindow 0 rmax 32768',file=sys.stderr,flush=True);"
                "time.sleep(.02);"
                "print('debug2: channel 0: request exec confirm 1',file=sys.stderr,flush=True);"
                "print('debug2: exec request accepted on channel 1',file=sys.stderr,flush=True);"
                "time.sleep(.02);"
                "print('debug2: exec request accepted on channel 0',file=sys.stderr,flush=True);"
                "time.sleep(.02);"
                "print('opaque response',flush=True)")
        result = ns["timed_ssh"]([sys.executable, "-c", fake], input=b"{}", timeout=2,
                                 capture_output=True, check=True)
        self.assertEqual(result.stdout, b"opaque response\n")
        self.assertEqual(result.stderr, b"")
        timings, = ns["phase_samples"]
        self.assertGreaterEqual(timings["handshake_auth_ms"], 0)
        self.assertGreaterEqual(timings["auth_to_first_reply_ms"], 0)
        self.assertEqual(set(timings), {"connect_ms", "handshake_auth_ms",
                                       "auth_to_first_reply_ms", "reply_to_exit_ms", "paired_001", "ssh_exec", "ssh_channel"})
        self.assertEqual(set(timings["ssh_channel"]),
                         {"auth_to_open_ms", "open_to_confirm_ms", "confirm_to_exec_ms"})
        self.assertLessEqual(abs(sum(timings["ssh_channel"].values())
                                 - timings["ssh_exec"]["auth_to_exec_request_ms"]), 2)
        self.assertEqual(set(timings["ssh_exec"]), {"auth_to_exec_request_ms",
                         "exec_request_to_ack_ms", "exec_ack_to_first_reply_ms"})
        self.assertLessEqual(abs(sum(timings["ssh_exec"].values())
                                 - timings["auth_to_first_reply_ms"]), 2)
        wrong_channel = fake.replace(
            "print('debug2: exec request accepted on channel 0',file=sys.stderr,flush=True);", "")
        ns["timed_ssh"]([sys.executable, "-c", wrong_channel], input=b"{}", timeout=2,
                        capture_output=True, check=True)
        self.assertIsNone(ns["phase_samples"][-1]["ssh_exec"])
        wrong_open = fake.replace(
            "print('debug2: channel 0: open confirm rwindow 0 rmax 32768',file=sys.stderr,flush=True);", "")
        ns["timed_ssh"]([sys.executable, "-c", wrong_open], input=b"{}", timeout=2,
                        capture_output=True, check=True)
        self.assertIsNone(ns["phase_samples"][-1]["ssh_channel"])
        self.assertIsNone(timings["paired_001"])
        ns["timed_ssh"]([sys.executable, "-c", "print('opaque response')"],
                        input=b"{}", timeout=2, capture_output=True, check=True)
        sample = ns["phase_samples"][-1]
        self.assertIsNone(sample["connect_ms"])
        self.assertIsNone(sample["handshake_auth_ms"])
        self.assertIsNone(sample["auth_to_first_reply_ms"])
        self.assertIsNone(sample["ssh_exec"])
        self.assertGreaterEqual(sample["reply_to_exit_ms"], 0)

    def test_passive_concurrency_counts_overlaps_without_exporting_trace_ids(self):
        from itertools import groupby
        import re
        shell = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        block = shell.split('if [ "$mode" = status_concurrency ]; then', 1)[1]
        probe = block.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        ns = {"json": json, "groupby": groupby, "re": re, "__name__": "fixture"}
        exec(compile(probe, "passive concurrency fixture", "exec"), ns)
        def row(second, key, stage, tool="status", scope="read"):
            event = {"schema": "agentops-mcp-trace/v1", "stage": stage,
                     "node": "gway-001", "tool": tool, "scope": scope,
                     "trace_id": f"{key:032x}", "principal": "private-fixture"}
            return json.dumps({"MESSAGE": json.dumps(event, separators=(",", ":")),
                               "__REALTIME_TIMESTAMP": str(second * 1000000)}).encode()

        rows = [row(999, 1, "transport"), row(1001, 2, "transport"),
                row(1002, 3, "transport"), row(1003, 4, "transport"),
                row(1004, 5, "transport"), row(1006, 1, "returned"),
                row(1006, 2, "returned"), row(1007, 3, "returned"),
                row(1008, 4, "uncertain"), row(1009, 5, "returned"),
                row(1010, 6, "transport"), row(1011, 6, "returned"),
                row(1012, 7, "transport"), row(1013, 8, "transport", tool="tasks"),
                row(1013, 9, "transport", scope="execute"),
                row(1014, 9, "returned"), row(1020, 10, "transport"),
                row(1020, 10, "transport"), row(1021, 10, "returned")]
        result = ns["summarize"](reversed(rows), 1000, 1300)
        self.assertEqual(result["arrival_concurrency"], {"1": 1, "2_to_4": 3, "5_or_more": 1})
        self.assertEqual(result["peak_observed"], 5)
        self.assertEqual((result["started"], result["matched"], result["incomplete"]), (8, 5, 3))
        self.assertEqual(result["uncertain"], 1)
        self.assertEqual(result["ambiguous"], 1)
        self.assertNotIn("private-fixture", json.dumps(result))
        self.assertNotIn("trace_id", json.dumps(result))
        self.assertEqual(ns["summarize"](rows[:1] + rows[5:6], 1000, 1300)["peak_observed"], 1)
        ns["MAX_ROWS"] = 2
        with self.assertRaisesRegex(ValueError, "collection limit"):
            ns["summarize"](rows[:2], 1000, 1300)

    def test_passive_mode_has_no_restart_or_cleanup_step(self):
        workflow = (ROOT / ".github/workflows/watchtower-routing-window.yml").read_text()
        self.assertEqual(workflow.count("if: inputs.operation == 'status_concurrency'"), 1)
        step = workflow.split("      - name: Read aggregate AgentOps status concurrency", 1)[1]
        self.assertIn("StrictHostKeyChecking=yes", step)
        self.assertNotIn("report $DEPLOYED_SHA", step)
        self.assertNotIn("systemctl", step)

    def test_warmup_matches_the_real_agentops_provider_selection_contract(self):
        shell = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        probe = shell.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        prime = next(node.value for node in ast.parse(probe).body
                     if isinstance(node, ast.Assign)
                     and any(isinstance(t, ast.Name) and t.id == "prime" for t in node.targets))
        request = ast.literal_eval(prime)
        pinned = Mock()
        pinned.node.node = "gway-001"
        pinned.invoke.return_value = {"result": {"providers": []}}
        ProviderTransport(pinned).invoke("gway-001", request, trusted_scope="read")
        payload = pinned.invoke.call_args.args[0]
        self.assertEqual(payload["operation"], "provider_select")
        self.assertEqual(payload["providers"], ["agentops"])
        self.assertNotIn("tool", payload)

    def test_status_probe_decodes_the_real_stdio_mcp_envelope(self):
        shell = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        mode = shell.split('if [ "$mode" = ssh_compare ]; then', 1)[1].split('if [ "$mode" = start ] ||', 1)[0]
        probe = mode.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        parser = next(n for n in ast.parse(probe).body
                      if isinstance(n, ast.FunctionDef) and n.name == "require_status")
        ns = {"json": json}
        exec(compile(ast.Module(body=[parser], type_ignores=[]), "status fixture", "exec"), ns)
        decode = ns["require_status"]
        good = {"content": [{"type": "text", "text": '{"active":false,"budget":{}}'}]}
        self.assertIsNone(decode(good))
        for bad in ({**good, "isError": True}, {"active": False}, {"content": []},
                    {"content": [{"type": "text", "text": '{"active":"false"}'}]}):
            with self.subTest(reply=bad), self.assertRaises(ValueError):
                decode(bad)

    def test_pilot_only_sets_request_local_001_switch_in_transient_dropin(self):
        workflow = (ROOT / ".github/workflows/watchtower-routing-window.yml").read_text()
        shell = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        self.assertIn("ssh_reuse_trial) action=start_reuse", workflow)
        self.assertIn("always() && (inputs.operation == 'routing_window' || inputs.operation == 'ssh_reuse_trial' || inputs.operation == 'ssh_warm_status_trial' || inputs.operation == 'ssh_warm_navigation_trial')",
                      workflow)
        self.assertIn('if [ "$mode" = start_reuse ]; then', shell)
        self.assertEqual(shell.count("Environment=GWAY_MCP_READ_SSH_MUX_001=1"), 1)
        self.assertLess(shell.index("--on-active=180s"),
                        shell.index("Environment=GWAY_MCP_READ_SSH_MUX_001=1"))
        self.assertIn("watchtower_read_ssh_reuse_trial=ready", shell)
        self.assertIn("DropInPaths", shell)

    def test_warm_window_is_manual_and_aggregates_proven_reuse(self):
        workflow = (ROOT / ".github/workflows/watchtower-routing-window.yml").read_text()
        script = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        self.assertIn("ssh_warm_status_trial) action=start_warm", workflow)
        self.assertIn("ssh_warm_navigation_trial) action=start_navigation", workflow)
        self.assertLess(script.index("--on-active=180s"),
                        script.index("Environment=GWAY_MCP_WARM_ANDROID_NAVIGATION_001=1"))
        self.assertLess(script.index("--on-active=180s"),
                        script.index("Environment=GWAY_MCP_WARM_AGENTOPS_STATUS_001=1"))
        parser = script.split("python3 -c '\n")[-1].rsplit("\n'\n", 1)[0]
        samples = [
            ("gway_mcp_directed_timing ", {"discovery_ms": 0, "forwarding_ms": 30,
                                          "outcome": "forwarded"}),
            ("gway_mcp_warm_status_ssh ", {"mode": "reused", "outcome": "ok",
                                          "setup_ms": 2, "elapsed_ms": 30}),
            ("gway_mcp_warm_status_ssh ", {"mode": "reused", "outcome": "error",
                                          "setup_ms": 1, "elapsed_ms": 31}),
            ("gway_mcp_warm_navigation_ssh ", {"mode": "reused", "outcome": "ok",
                                              "setup_ms": 3, "elapsed_ms": 45}),
            ("gway_mcp_warm_status_ssh ", {"mode": "unknown", "outcome": "ok",
                                          "setup_ms": 0, "elapsed_ms": 0}),
        ]
        out = subprocess.run([sys.executable, "-c", parser],
                             input="\n".join(p + json.dumps(e) for p, e in samples),
                             text=True, capture_output=True, check=True).stdout
        result = json.loads(out.split("=", 1)[1])
        self.assertEqual(result["warm_navigation"], {
            "reused": {"ok": 1, "error": 0, "median_ms": 45,
                       "max_ms": 45, "setup_median_ms": 3},
        })
        self.assertEqual(result["warm_status"], {
            "reused": {"ok": 1, "error": 1, "median_ms": 30,
                       "max_ms": 30, "setup_median_ms": 2},
        })

    def test_report_prints_only_aggregates(self):
        script = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        parser = script.split("python3 -c '\n")[-1].rsplit("\n'\n", 1)[0]
        prefix = "gway_mcp_directed_timing "
        fixture = ["ignore sensitive line", prefix + json.dumps({
            "discovery_ms": 2, "forwarding_ms": 12, "outcome": "forwarded",
        }), prefix + json.dumps({
            "discovery_ms": 4, "forwarding_ms": 8, "outcome": "forwarded",
        }), prefix + json.dumps({
            "discovery_ms": 5, "forwarding_ms": None, "outcome": "not_forwarded",
        }), prefix + json.dumps({
            "discovery_ms": 5, "forwarding_ms": 8, "outcome": "forwarded", "extra": "do not emit",
        })]
        out = subprocess.run([sys.executable, "-c", parser], input="\n".join(fixture),
                             text=True, capture_output=True, check=True).stdout
        self.assertNotIn("sensitive", out)
        self.assertNotIn("extra", out)
        self.assertEqual(json.loads(out.split("=", 1)[1]), {
            "discovery_ms": {"median": 3, "max": 4},
            "forwarding_ms": {"median": 10, "max": 12},
            "forwarded": 2, "incomplete": 1,
        })

    def test_android_summary_keeps_status_and_navigation_separate(self):
        script = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        parser = script.split("python3 -c '\n")[-1].rsplit("\n'\n", 1)[0]
        prefix = "gway_mcp_directed_timing "
        fixture = [
            {"discovery_ms": 4, "forwarding_ms": 8, "outcome": "forwarded",
             "android_path": {"kind": "status", "usb_ms": 5, "usb_calls": 17}},
            {"discovery_ms": 6, "forwarding_ms": 8, "outcome": "forwarded",
             "android_path": {"kind": "navigation", "usb_ms": 3, "usb_calls": 2,
                              "usb_input_ms": 2, "sensitive": "must not appear"}},
        ]
        out = subprocess.run([sys.executable, "-c", parser],
                             input="\n".join(prefix + json.dumps(row) for row in fixture),
                             text=True, capture_output=True, check=True).stdout
        self.assertNotIn("sensitive", out)
        result = json.loads(out.split("=", 1)[1])
        self.assertEqual(result["forwarded"], 2)
        samples = result["android_path"]
        self.assertNotIn("usb_calls", samples["status"])
        self.assertEqual(samples["status"]["usb_ms"], {"samples": 1, "median": 5, "max": 5})
        self.assertEqual(samples["navigation"]["usb_input_ms"]["median"], 2)
