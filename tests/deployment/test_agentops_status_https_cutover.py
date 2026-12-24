"""Local, hardware-free operator cutover contract tests."""
import importlib.util
import json
import ssl
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("status_cutover", ROOT / "scripts/agentops-status-https-cutover.py")
cutover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cutover)


class CutoverTests(unittest.TestCase):
    @patch.object(cutover.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="arthe", pw_dir="/home/arthe"))
    @patch.object(cutover.os, "geteuid", return_value=1000)
    @patch.object(cutover.Path, "home", return_value=Path("/home/arthe"))
    def test_repo_prs_cutover_rejects_wrong_worker_identity(self, *_identity):
        with patch.object(cutover, "run", return_value=b"root\n"), \
                patch.object(cutover.os, "readlink") as link:
            with self.assertRaises(PermissionError):
                cutover.require_repo_prs_provider("a" * 40)
            link.assert_not_called()

    @patch.object(cutover.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="arthe", pw_dir="/home/arthe"))
    @patch.object(cutover.os, "geteuid", return_value=1000)
    @patch.object(cutover.Path, "home", return_value=Path("/home/arthe"))
    def test_repo_prs_cutover_delegates_to_exact_active_runtime(self, *_identity):
        runtime = "a" * 40
        target = "releases/" + runtime
        proof = b"repo_prs_provider=reviewed\n"
        with (patch.object(cutover.os, "readlink", return_value=target) as link,
              patch.object(cutover, "run", side_effect=lambda *args, **kwargs: b"arthe\n" if args[0] == "/usr/bin/systemctl" else run.return_value, return_value=proof) as run):
            cutover.require_repo_prs_provider(runtime)
            args = run.call_args.args
            self.assertEqual(args[:4], ("/usr/bin/python3", "-B", "-I", "-c"))
            self.assertIn("from gway_remote.mcp_repo_prs_preflight import require_repo_prs_provider", args[4])
            compile(args[4], "<repo-prs-preflight>", "exec")
            self.assertEqual(args[5], str(cutover.STAGED.parent / target))
            self.assertEqual(run.call_args.kwargs, {"limit": 15})
            self.assertEqual(link.call_count, 2)
            for bad in (b"", b"repo_prs_provider=reviewed\nextra\n"):
                run.return_value = bad
                with self.assertRaisesRegex(RuntimeError, "proof did not match"):
                    cutover.require_repo_prs_provider(runtime)
            run.return_value = proof
            link.side_effect = [target, "releases/" + "b" * 40]
            with self.assertRaisesRegex(RuntimeError, "proof did not match"):
                cutover.require_repo_prs_provider(runtime)
            run.reset_mock()
            link.side_effect = None
            link.return_value = "releases/" + "b" * 40
            with self.assertRaisesRegex(RuntimeError, "unexpected active release"):
                cutover.require_repo_prs_provider(runtime)
            with self.assertRaises(ValueError):
                cutover.require_repo_prs_provider("../unsafe")
            self.assertTrue(all(c.args[0] == "/usr/bin/systemctl" for c in run.call_args_list))

    @patch.object(cutover.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="arthe", pw_dir="/home/arthe"))
    @patch.object(cutover.os, "geteuid", return_value=1000)
    @patch.object(cutover.Path, "home", return_value=Path("/home/arthe"))
    def test_repo_prs_cutover_bootstraps_only_selected_release(self, *_identity):
        # Exercise the real isolated interpreter without any live provider:
        # an absent helper in the selected release must not import the checkout.
        runtime = "a" * 40
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            release = prefix / "releases" / runtime
            package = release / "gway_remote"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("")
            helper = package / "mcp_repo_prs_preflight.py"
            helper.write_text("def require_repo_prs_provider():\n    return None\n")
            staged = prefix / "current"
            staged.symlink_to("releases/" + runtime)
            real_run = cutover.run
            with patch.object(cutover, "STAGED", staged), patch.object(cutover, "run", side_effect=lambda *args, **kwargs: b"arthe\n" if args[0] == "/usr/bin/systemctl" else real_run(*args, **kwargs)):
                cutover.require_repo_prs_provider(runtime)
                helper.unlink()
                with self.assertRaises(cutover.subprocess.CalledProcessError):
                    cutover.require_repo_prs_provider(runtime)

    def test_typed_routes_are_fixed_and_independently_reversible(self):
        for name in ("recurring-get", "task-cancel", "github-commit-checks", "github-workflow-runs", "github-branch-rules"):
            _, flag, _, _, path, content = cutover.next_route_spec("node", name)
            self.assertEqual(path.name, f"99-agentops-{name}.conf")
            self.assertIn(flag, content)
            self.assertNotEqual(path, cutover.schedule_drop("node"))
            self.assertNotEqual(path, cutover.task_drop("node"))
        with self.assertRaises(ValueError):
            cutover.next_route_phase("enable-shell", "a" * 40)

    def test_typed_route_rolls_back_listener_if_node_restart_fails(self):
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "require_task_provider"),
              patch.object(cutover, "next_route_preflight"),
              patch.object(cutover, "next_route_apply", side_effect=RuntimeError("node failed")),
              patch.object(cutover, "remote", side_effect=[
                   b"typed_route_preflight=task-cancel", b"typed_route_enable=task-cancel",
                   b"typed_route_rollback=task-cancel"]) as remote):
            with self.assertRaisesRegex(RuntimeError, "node failed"):
                cutover.next_route_phase("enable-task-cancel", "a" * 40)
            self.assertEqual([c.args[0] for c in remote.call_args_list], [
                "watchtower-preflight-task-cancel", "watchtower-enable-task-cancel",
                "watchtower-rollback-task-cancel"])

    def test_typed_route_cannot_enable_if_peer_did_not_pass_preflight(self):
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "require_task_provider"),
              patch.object(cutover, "next_route_preflight"),
              patch.object(cutover, "remote", return_value=b"no"),
              patch.object(cutover, "next_route_apply") as apply):
            with self.assertRaisesRegex(RuntimeError, "preflight did not match"):
                cutover.next_route_phase("enable-recurring-get", "a" * 40)
            apply.assert_not_called()

    def test_linked_pr_cutover_validates_provider_before_touching_either_peer(self):
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "require_repo_prs_provider",
                           side_effect=RuntimeError("provider not reviewed")) as check,
              patch.object(cutover, "next_route_preflight") as preflight,
              patch.object(cutover, "next_route_apply") as apply,
              patch.object(cutover, "remote", return_value=b"typed_route_rollback=github-issue-prs") as remote):
            for action in ("preflight", "enable", "verify"):
                with self.subTest(action=action), self.assertRaisesRegex(RuntimeError, "provider not reviewed"):
                    cutover.next_route_phase(action + "-github-issue-prs", "a" * 40)
            self.assertEqual([call.args for call in check.call_args_list], [("a" * 40,)] * 3)
            preflight.assert_not_called()
            apply.assert_not_called()
            remote.assert_not_called()
            check.reset_mock()
            cutover.next_route_phase("rollback-github-issue-prs", "a" * 40)
            check.assert_not_called()
            apply.assert_called_once_with("node", "github-issue-prs", False)
            remote.assert_called_once_with("watchtower-rollback-github-issue-prs", runtime="a" * 40)

    def test_linked_pr_provider_uses_canonical_installed_registry_and_catalog(self):
        from gway_remote import mcp_repo_prs_preflight as gate
        from gway_remote.mcp_https_read_contract import REPO_PRS_PROVIDER_SHA
        from gway_remote.mcp_installed_providers import discover_installed_providers

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            registry = home / "providers"
            registry.mkdir(mode=0o755)
            executable = home / ".local/share/gway-repo/releases" / REPO_PRS_PROVIDER_SHA / "bin/gway-repo-mcp"
            executable.parent.mkdir(parents=True)
            executable.write_text("#!/bin/sh\nexit 1\n")
            executable.chmod(0o755)
            manifest = registry / "repo.json"
            declared = {"source_id": "repo", "revision": REPO_PRS_PROVIDER_SHA,
                        "executable": str(executable), "argv": [str(executable)]}
            manifest.write_text(json.dumps(declared))
            manifest.chmod(0o644)
            schema = {"type": "object", "properties": {
                "repository": {"type": "string"}, "number": {"type": "integer", "minimum": 1}},
                "required": ["repository", "number"], "additionalProperties": False}
            tool = {"name": "prs", "annotations": {"readOnlyHint": True}, "inputSchema": schema}

            original_lstat = Path.lstat
            owners = {registry: 0, manifest: 0}

            def root_owned(path):
                info = original_lstat(path)
                if path in owners:
                    return SimpleNamespace(st_uid=owners[path], st_mode=info.st_mode, st_size=info.st_size)
                return info

            with (patch.object(Path, "home", return_value=home),
                  patch.object(Path, "lstat", root_owned),
                  patch.object(gate, "discover_installed_providers",
                               side_effect=lambda: discover_installed_providers(registry)),
                  patch("gway_remote.mcp_node_providers.os.geteuid", return_value=1000),
                  patch("gway_remote.mcp_node_providers.pwd.getpwuid",
                        return_value=SimpleNamespace(pw_name="arthe")),
                  patch("gway_remote.mcp_node_providers.list_source_tools",
                        return_value=[tool]) as catalog):
                gate.require_repo_prs_provider()
                registration = catalog.call_args.args[0]
                self.assertEqual(registration.revision, REPO_PRS_PROVIDER_SHA)
                self.assertEqual(registration.argv, (str(executable),))
                self.assertEqual(registration.run_as, "arthe")
                catalog.reset_mock()

                # The runtime's real directory, manifest and executable checks
                # must fail *before* any provider process is opened.
                for path, bad_mode, good_mode in ((registry, 0o777, 0o755),
                                                  (manifest, 0o666, 0o644),
                                                  (executable, 0o777, 0o755),
                                                  (executable, 0o644, 0o755)):
                    with self.subTest(path=path.name, mode=bad_mode):
                        try:
                            path.chmod(bad_mode)
                            with self.assertRaises(ValueError):
                                gate.require_repo_prs_provider()
                        finally:
                            path.chmod(good_mode)
                owners[registry] = 1000
                try:
                    with self.assertRaisesRegex(ValueError, "untrusted provider installation directory"):
                        gate.require_repo_prs_provider()
                finally:
                    owners[registry] = 0
                target = executable.with_name("other")
                executable.rename(target)
                executable.symlink_to(target)
                try:
                    with self.assertRaisesRegex(ValueError, "unsafe provider executable"):
                        gate.require_repo_prs_provider()
                finally:
                    executable.unlink()
                    target.rename(executable)
                for update in ({"revision": "0" * 40}, {"argv": [str(executable), "--other"]}):
                    manifest.write_text(json.dumps({**declared, **update}))
                    with self.assertRaisesRegex(RuntimeError, "reviewed linked-PR release"):
                        gate.require_repo_prs_provider()
                manifest.write_text(json.dumps({**declared, "unknown": True}))
                with self.assertRaisesRegex(ValueError, "invalid provider manifest"):
                    gate.require_repo_prs_provider()
                manifest.write_text(json.dumps(declared))
                catalog.assert_not_called()

                # Canonical discovery rejects malformed/duplicate catalogs and
                # the same access classifier rejects a destructive declaration.
                for tools in ([], [tool, tool], [{**tool, "annotations": {"readOnlyHint": False}}],
                              [{**tool, "annotations": {"readOnlyHint": True, "destructiveHint": True}}],
                              [{**tool, "inputSchema": {"type": "array"}}],
                              [{**tool, "inputSchema": {**schema, "properties": {
                                  **schema["properties"], "number": {"type": "integer", "minimum": True}}}}],
                              [{**tool, "inputSchema": {**schema, "required": ["repository"]}}],
                              [{**tool, "inputSchema": {**schema, "properties": {
                                  **schema["properties"], "number": {"type": "string"}}}}]):
                    with self.subTest(tools=tools), self.assertRaises(RuntimeError):
                        catalog.return_value = tools
                        gate.require_repo_prs_provider()
                catalog.return_value = [tool]
                gate.require_repo_prs_provider()

    def test_linked_pr_workflow_exposes_only_existing_owner_cutover_phases(self):
        flow = (ROOT / ".github/workflows/agentops-status-https-cutover.yml").read_text()
        for phase in ("preflight", "enable", "verify", "rollback"):
            name = phase + "-github-issue-prs"
            self.assertIn(name, flow)
            self.assertIn(name, cutover.NEXT_ROUTE_PHASES)
        self.assertIn("*-github-issue-prs|", flow)
        self.assertNotIn("pull_request:", flow)

    def test_scheduled_pilot_requires_exact_rollout_and_drop_is_independent(self):
        node_drop = cutover.schedule_drop("node")
        self.assertNotEqual(node_drop, cutover.task_drop("node"))
        self.assertEqual(node_drop.name, "99-agentops-scheduled-get.conf")
        with patch.object(cutover, "verify_runtime") as verify:
            with self.assertRaises(ValueError):
                cutover.require_schedule_runtime("watchtower", "a" * 40)
            verify.assert_not_called()

    def test_scheduled_pilot_rolls_back_watchtower_on_node_error(self):
        with (patch.object(cutover, "schedule_preflight"),
              patch.object(cutover, "schedule_apply", side_effect=RuntimeError("worker failed")),
              patch.object(cutover, "remote", side_effect=[
                   b"scheduled_get_preflight_watchtower=ok\nscheduled_get_watchtower=enabled",
                   b"scheduled_get_watchtower=disabled"]) as remote):
            with self.assertRaisesRegex(RuntimeError, "worker failed"):
                cutover.schedule_phase("enable-scheduled-get", cutover.SCHEDULE_RUNTIME)
        self.assertEqual([call.args[0] for call in remote.call_args_list],
                         ["watchtower-enable-scheduled-get", "watchtower-rollback-scheduled-get"])

    def test_scheduled_pilot_refuses_non_timing_output(self):
        for receipt, accepted in ((b"scheduled_get_https_ms=42,51,37", True),
                                  (b"scheduled_get_https_ms=42\nprivate", False)):
            with (patch.object(cutover, "require_schedule_runtime"),
                  patch.object(cutover, "schedule_ready"),
                  patch.object(cutover, "remote", return_value=receipt),
                  patch("builtins.print") as output):
                if accepted:
                    cutover.schedule_phase("verify-scheduled-get", cutover.SCHEDULE_RUNTIME)
                    output.assert_called_once_with(receipt.decode(), flush=True)
                else:
                    with self.assertRaises(RuntimeError):
                        cutover.schedule_phase("verify-scheduled-get", cutover.SCHEDULE_RUNTIME)
                    output.assert_not_called()

    def test_task_inspection_only_checks_fixed_commands_and_never_executes_them(self):
        from types import SimpleNamespace
        with (tempfile.TemporaryDirectory() as root,
              patch.object(cutover, "UNITS", Path(root)),
              patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "run", return_value=b"active"),
              patch.object(cutover, "task_process", return_value=(b"1" * 32, b"42")),
              patch.object(cutover, "exact_v3_drop"),
              patch.object(cutover, "service_flag", side_effect=(True, True, False)),
              patch.object(cutover.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as policy,
              patch.object(cutover, "systemctl") as service):
            report = cutover.task_inspection("watchtower", cutover.TASK_GATEWAY_RUNTIME)
        self.assertIn("task_drop=no task_loaded=no", report)
        self.assertIn("restart_policy=yes", report)
        self.assertEqual(policy.call_count, 6)
        for call in policy.call_args_list:
            self.assertEqual(call.args[0][:4], ("/usr/bin/sudo", "-n", "-l", "--"))
            self.assertTrue(call.kwargs["capture_output"])
        service.assert_not_called()

    def test_inspection_does_not_forward_unrecognized_remote_output(self):
        with (patch.object(cutover, "task_inspection", return_value="active=yes"),
              patch.object(cutover, "remote", return_value=b"unrecognized text"),
              patch("builtins.print") as output):
            with self.assertRaises(RuntimeError):
                cutover.inspect_task_status("a" * 40)
        output.assert_called_once_with("task_status_inspect_node active=yes", flush=True)

    def test_task_failure_classifies_sudo_but_omits_stderr(self):
        from subprocess import CalledProcessError
        with self.assertRaises(cutover.TaskCutoverError) as thrown:
            with cutover.task_step("watchtower", "stage-install"):
                raise CalledProcessError(1, ["contains-private-data"],
                                         stderr=b"sudo: a password is required\nprivate-data")
        self.assertEqual(str(thrown.exception),
                         "task_status_failure host=watchtower stage=stage-install reason=sudo-denied")

    def test_task_failure_forwards_only_single_fixed_watchtower_marker(self):
        from subprocess import CalledProcessError
        for stderr, stage in (
            (b"private text\ntask_status_failure host=watchtower stage=daemon-reload reason=command-failed\n",
             "daemon-reload"),
            (b"task_status_failure host=watchtower stage=other reason=command-failed", "ssh-transport"),
            (b"task_status_failure host=node stage=daemon-reload reason=command-failed", "ssh-transport"),
        ):
            with self.subTest(stderr=stderr), patch.object(cutover, "remote", side_effect=CalledProcessError(
                    1, ["ssh"], stderr=stderr)):
                with self.assertRaises(cutover.TaskCutoverError) as thrown:
                    cutover.remote_task("watchtower-enable-task-status", "a" * 40)
                self.assertEqual(str(thrown.exception),
                                 f"task_status_failure host=watchtower stage={stage} reason=command-failed")

    def test_startup_evidence_pins_unit_time_and_fixed_tags(self):
        base = cutover.TASK_EVIDENCE_START_US
        jsonl = (
            {"__REALTIME_TIMESTAMP": str(base - 1), "_PID": "1", "UNIT": cutover.GATEWAY,
             "MESSAGE": "Started too early"},
            {"__REALTIME_TIMESTAMP": str(base + 2000), "_PID": "1", "UNIT": "other.service",
             "MESSAGE": "Started other"},
            {"__REALTIME_TIMESTAMP": str(base + 3000), "_PID": "1", "UNIT": cutover.GATEWAY,
             "MESSAGE": "Started Private MCP"},
            {"__REALTIME_TIMESTAMP": str(base + 4000), "_SYSTEMD_UNIT": cutover.GATEWAY,
             "MESSAGE": "PermissionError: some private detail"},
            {"__REALTIME_TIMESTAMP": str(base + 5000), "_SYSTEMD_UNIT": cutover.GATEWAY,
             "MESSAGE": "unrelated private value"},
        )
        raw = b"\n".join(json.dumps(x).encode() for x in jsonl)
        self.assertEqual(cutover.task_startup_summary(raw), [(3, "started"), (4, "python-error")])

    def test_startup_evidence_rejects_unknown_remote_lines(self):
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "remote_task", return_value=b"private output\ntask_status_startup_count=1"),
              patch("builtins.print") as out):
            with self.assertRaises(RuntimeError):
                cutover.inspect_task_startup(cutover.TASK_GATEWAY_RUNTIME)
        out.assert_not_called()

    def test_task_runtime_pins_each_host_without_latest_fallback(self):
        with patch.object(cutover, "verify_runtime") as verify:
            cutover.verify_task_runtime("node", cutover.TASK_GATEWAY_RUNTIME)
            verify.assert_called_once_with("node", cutover.TASK_NODE_RUNTIME)
            verify.reset_mock()
            cutover.verify_task_runtime("watchtower", cutover.TASK_GATEWAY_RUNTIME)
            verify.assert_called_once_with("watchtower", cutover.TASK_GATEWAY_RUNTIME)
            with self.assertRaises(ValueError):
                cutover.verify_task_runtime("node", "a" * 40)

    def test_waits_for_new_invocation_then_http_readiness(self):
        previous = (b"a" * 32, b"40")
        next_process = (b"b" * 32, b"41")
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "task_process", side_effect=[
                  None, previous, next_process, next_process,
                  next_process, next_process, next_process]),
              patch.object(cutover, "service_flag", return_value=True) as flags,
              patch.object(cutover, "task_http_ready", side_effect=[False, True]) as http,
              patch.object(cutover.time, "sleep")):
            cutover.check_task_service("watchtower", cutover.TASK_GATEWAY_RUNTIME, True,
                                       previous=previous)
        self.assertEqual(http.call_count, 2)
        self.assertEqual([c.args[2] for c in flags.call_args_list], [b"41"] * 3)

    def test_missing_flags_and_http_timeout_are_distinct(self):
        active = (b"b" * 32, b"41")
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "task_process", return_value=active),
              patch.object(cutover, "service_flag", return_value=False) as flags,
              patch.object(cutover, "task_http_ready", return_value=False) as http,
              patch.object(cutover.time, "sleep")):
            with self.assertRaisesRegex(cutover.TaskCutoverError, "stage=verify-service-flags"):
                cutover.check_task_service("watchtower", cutover.TASK_GATEWAY_RUNTIME, True)
            http.assert_not_called()
            flags.return_value = True
            with self.assertRaisesRegex(cutover.TaskCutoverError, "stage=verify-http-readiness"):
                cutover.check_task_service("watchtower", cutover.TASK_GATEWAY_RUNTIME, True)
        self.assertEqual(http.call_count, 10)

    def test_replacement_during_http_probe_is_never_credited(self):
        active = (b"b" * 32, b"41")
        other = (b"c" * 32, b"42")
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "task_process", side_effect=[active, active, active, other, other]),
              patch.object(cutover, "service_flag", return_value=True),
              patch.object(cutover, "task_http_ready", return_value=True),
              patch.object(cutover.time, "sleep")):
            with self.assertRaisesRegex(cutover.TaskCutoverError, "stage=verify-http-readiness"):
                cutover.check_task_service("watchtower", cutover.TASK_GATEWAY_RUNTIME, True)

    def test_grep_denial_is_not_misreported_as_flag_absent(self):
        from types import SimpleNamespace
        with patch.object(cutover.subprocess, "run",
                          return_value=SimpleNamespace(returncode=1, stderr=b"sudo denied")):
            with self.assertRaises(PermissionError):
                cutover.service_flag("example", cutover.TASK_FLAG, b"42")

    def test_missing_task_flag_policy_stops_before_flag_install_or_restart(self):
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "exact_v3_drop"),
              patch.object(cutover, "service_flag", return_value=True),
              patch.object(cutover, "task_flag_policy", return_value=False),
              patch.object(cutover, "install_file") as install,
              patch.object(cutover, "systemctl") as systemctl):
            with self.assertRaisesRegex(cutover.TaskCutoverError, "reason=sudo-denied"):
                cutover.task_status_config("watchtower", cutover.TASK_GATEWAY_RUNTIME, True)
        install.assert_not_called()
        systemctl.assert_not_called()

    def test_current_runtime_verification_never_configures_or_restarts(self):
        runtime = "1" * 40
        with (patch.object(cutover, "require_task_provider"),
              patch.object(cutover, "check_task_service") as check,
              patch.object(cutover, "remote_task", return_value=b"task_status_https_returned=1") as remote,
              patch.object(cutover, "task_status_config") as configure,
              patch.object(cutover, "systemctl") as service):
            cutover.task_status_phase("verify-task-status-current", runtime)
        check.assert_called_once_with("node", runtime, True, current=True)
        remote.assert_called_once_with("watchtower-verify-task-status-current", runtime)
        configure.assert_not_called()
        service.assert_not_called()

    def test_route_trace_counts_only_fixed_task_metadata(self):
        trace_id = "f" * 32
        record = {"schema": "agentops-mcp-trace/v1", "node": "gway-001",
                  "tool": "task_status", "trace_id": trace_id}
        records = [
            json.dumps({**record, "transport": "ssh", "stage": "transport", "scope": "read"}),
            json.dumps({**record, "stage": "returned"}),
            json.dumps({**record, "tool": "status", "stage": "transport", "scope": "execute"}),
            "gway_outbound_read operation=agentops_task_status outcome=returned elapsed_ms=89",
            "gway_outbound_read operation=agentops_task_status outcome=unexpected elapsed_ms=21",
            "agentops_status_channel_connection_error",
        ]
        counts = cutover.task_route_counts("\n".join(records).encode())
        self.assertEqual(counts, {"ssh_read": 1, "ssh_execute": 0, "ssh_returned": 1,
                                 "https_returned": 1, "https_uncertain": 0, "tls_errors": 1})

    def test_task_trace_refuses_unexpected_remote_output(self):
        with (patch.object(cutover, "task_trace_snapshot"),
              patch.object(cutover, "remote_task", return_value=b"unexpected"),
              patch.object(cutover, "systemctl") as service):
            with self.assertRaisesRegex(RuntimeError, "unrecognized task trace receipt"):
                cutover.trace_task_status(cutover.TASK_TRACE_RUNTIME)
        service.assert_not_called()

    def test_task_trace_dispatch_never_changes_services(self):
        with (patch.object(cutover, "trace_task_status") as trace,
              patch.object(cutover, "task_status_config") as configure):
            cutover.task_status_phase("trace-task-status", cutover.TASK_TRACE_RUNTIME)
        trace.assert_called_once_with(cutover.TASK_TRACE_RUNTIME)
        configure.assert_not_called()

    def test_only_manual_owner_trigger(self):
        text = (ROOT / ".github/workflows/agentops-status-https-cutover.yml").read_text()
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("github.actor == 'arthexis'", text)
        self.assertIn("github.ref == 'refs/heads/main'", text)
        self.assertNotIn("\n  push:", text)
        self.assertNotIn("\n  schedule:", text)
        self.assertNotIn("secrets.", text)

    def test_certificates_are_individually_trusted_and_purpose_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            for role, ip, purpose in (("node", None, "sslclient"),
                                      ("watchtower", "10.18.2.1", "sslserver")):
                with self.subTest(role=role):
                    leaf = cutover.cert(workspace, role, ip)
                    self.assertNotIn(b"PRIVATE KEY", leaf)
                    ssl.PEM_cert_to_DER_cert(leaf.decode())
                    args = ("-verify_ip", ip) if ip else ()
                    bundle = str(workspace / "leaf.pem")
                    cutover.run("/usr/bin/openssl", "verify", "-purpose", purpose, *args,
                                "-CAfile", bundle, bundle)

    def test_addresses_and_input_files_are_narrow(self):
        self.assertEqual(cutover.private("10.1.2.3"), "10.1.2.3")
        for address in ("127.0.0.1", "1.2.3.4", "10.1.2.3/32", "0.0.0.0"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                cutover.private(address)
        with self.assertRaises(ValueError):
            cutover.public_cert(b"-----BEGIN PRIVATE KEY-----")
        with self.assertRaises(ValueError):
            cutover.remote("sh")

    def test_boot_enable_requires_real_recent_https_success(self):
        with (patch.object(cutover.sys, "argv", ["cutover", "verify-enable", cutover.RUNTIME]),
              patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "systemctl") as service,
              patch.object(cutover, "remote", return_value=b"unrelated")):
            with self.assertRaises(RuntimeError):
                cutover.main()
            service.assert_called_once_with("is-active", "--quiet", cutover.WORKER)

    def test_stage_v2_preserves_current_settings_and_refuses_unknown_override(self):
        node = (b"GWAY_AGENTOPS_STATUS_ORIGIN=https://10.0.0.1:19443\n"
                b"GWAY_AGENTOPS_STATUS_LOCAL_WG=10.0.0.2\n")
        updated = cutover.v2_environment(node, "node")
        self.assertEqual(updated, node + cutover.V2_FLAG + b"\n")
        self.assertEqual(cutover.v2_environment(updated, "node"), updated)
        for suffix in (b"GWAY_AGENTOPS_STATUS_EXTENDED_READS=0\n", b"UNRELATED=1\n", node):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                cutover.v2_environment(node + suffix, "node")

    def test_stage_has_no_restart_and_observes_both_exact_results(self):
        from unittest.mock import Mock
        with (patch.object(cutover.sys, "argv", ["cutover", "stage-v2", cutover.RUNTIME]),
              patch.object(cutover, "verify_runtime"), patch.object(cutover, "stage_v2") as stage,
              patch.object(cutover, "systemctl") as service,
              patch.object(cutover, "remote", return_value=b"cutover_v2_staged=watchtower")):
            cutover.main()
            stage.assert_called_once_with("node")
            service.assert_not_called()
        with (patch.object(cutover.sys, "argv", ["cutover", "verify-v2", "1" * 40]),
              patch.object(cutover, "verify_runtime"), patch.object(cutover, "remote",
                   return_value=b'cutover_v2_evidence={"android_status":2,"github_workflow_status":0}')):
            with self.assertRaises(RuntimeError):
                cutover.main()


    def test_observe_summary_compatibility_gate(self):
        tool = {"annotations": {"readOnlyHint": True},
                "inputSchema": {"properties": {}}}
        self.assertFalse(cutover.advertises_observe_summary(tool))
        tool["inputSchema"]["properties"]["summary_only"] = {"type": "boolean"}
        self.assertTrue(cutover.advertises_observe_summary(tool))
        tool["annotations"]["readOnlyHint"] = False
        self.assertFalse(cutover.advertises_observe_summary(tool))
