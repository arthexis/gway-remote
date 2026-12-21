"""Offline end-to-end receipt tests for the fixed gway-001 workflow script.

All external commands are intercepted. The production script's fixed user and
checkout paths are substituted only in the copied test fixture.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "scripts/deploy-webos-tv.sh"
SHA = "a" * 40
OTHER = "b" * 40


def executable(path, contents):
    path.write_text("#!/bin/sh\nset -eu\n" + contents)
    path.chmod(0o755)


def fixture(tmp_path):
    checkout = tmp_path / "trusted-checkout"
    (checkout / ".git").mkdir(parents=True)
    (checkout / "scripts").mkdir()
    state = tmp_path / "state"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    source = SOURCE.read_text()
    assert 'checkout="/home/arthe/Repos/gway-webos-tv"' in source
    assert 'state_dir="/home/arthe/.local/state/gway-webos-tv"' in source
    source = source.replace('checkout="/home/arthe/Repos/gway-webos-tv"',
                            f'checkout="{checkout}"')
    source = source.replace('state_dir="/home/arthe/.local/state/gway-webos-tv"',
                            f'state_dir="{state}"')
    script = tmp_path / "orchestrate.sh"
    script.write_text(source)
    script.chmod(0o755)
    executable(bindir / "id", 'if [ "$1" = "-un" ]; then echo arthe; else exit 3; fi\n')
    executable(bindir / "gh", """case "$*" in
  *"branches/main"*) echo "$MOCK_MAIN_SHA";;
  *"actions/workflows/tests.yml/runs"*) echo "$MOCK_CI_STATE";;
  *) echo "Unexpected gh call" >&2; exit 3;;
esac
""")
    executable(bindir / "git", """case "$*" in
  *"status --porcelain") :;;
  *"fetch --quiet origin main") :;;
  *"rev-parse refs/remotes/origin/main") echo "$MOCK_MAIN_SHA";;
  *"switch main") :;;
  *"merge --ff-only"*) :;;
  *"rev-parse HEAD") echo "$MOCK_MAIN_SHA";;
  *) echo "Unexpected git call: $*" >&2; exit 3;;
esac
""")
    executable(checkout / "deploy.sh",
               'printf "node:%s\\n" "$GWAY_WEBOS_EXPECTED_SHA" >> "$MOCK_CALLS"\n')
    executable(bindir / "python3",
               'printf "tv:%s\\n" "$*" >> "$MOCK_CALLS"\nexit "$MOCK_TV_EXIT"\n')
    env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ["PATH"],
               MOCK_MAIN_SHA=SHA, MOCK_CI_STATE="completed:success",
               MOCK_TV_EXIT="10", MOCK_CALLS=str(tmp_path / "calls"))
    return script, state, env


def run(script, env):
    return subprocess.run(["bash", str(script)], env=env, text=True, capture_output=True)



class WebOSDeployScriptTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="webos-script-")
        self.temp_path = Path(self._temporary.name)

    def tearDown(self):
        self._temporary.cleanup()

    def test_offline_defer_requires_manual_rerun_without_new_commit(self):
        tmp_path = self.temp_path
        script, state, env = fixture(tmp_path)
        state.mkdir()
        (state / "auto-deployed-sha").write_text(SHA + "\n")  # Old misleading receipt.
        result = run(script, env)
        assert result.returncode == 0, result.stderr
        assert "TV power/network unavailable" in result.stdout
        assert "TV not updated" in result.stdout
        assert "Run again manually when the TV is reachable" in result.stdout
        assert "automatic retry" not in result.stdout
        assert not (state / "tv-installed-sha").exists()
        assert (tmp_path / "calls").read_text().splitlines() == [
            "node:" + SHA, "tv:scripts/auto-tv-deploy.py --require-online"]
        env["MOCK_TV_EXIT"] = "0"
        result = run(script, env)
        assert result.returncode == 0, result.stderr
        assert (state / "tv-installed-sha").read_text().strip() == SHA
        result = run(script, env)
        assert result.returncode == 0, result.stderr
        calls = (tmp_path / "calls").read_text().splitlines()
        assert calls.count("node:" + SHA) == 3
        assert calls.count("tv:scripts/auto-tv-deploy.py --require-online") == 2

    def test_real_tv_failure_does_not_claim_receipt(self):
        tmp_path = self.temp_path
        script, state, env = fixture(tmp_path)
        env["MOCK_TV_EXIT"] = "1"
        result = run(script, env)
        assert result.returncode == 1
        assert "TV installation failed" in result.stdout
        assert not (state / "tv-installed-sha").exists()

    def test_developer_access_unavailable_has_distinct_deferred_status(self):
        script, state, env = fixture(self.temp_path)
        env["MOCK_TV_EXIT"] = "11"
        result = run(script, env)
        assert result.returncode == 0, result.stderr
        assert "Developer Mode SSH unavailable" in result.stdout
        assert "TV not updated" in result.stdout
        assert "then run again manually" in result.stdout
        assert not (state / "tv-installed-sha").exists()
        env["MOCK_TV_EXIT"] = "0"
        assert run(script, env).returncode == 0
        assert (state / "tv-installed-sha").read_text().strip() == SHA

    def test_manual_service_and_workflow_invocations_share_lock(self):
        script, state, env = fixture(self.temp_path)
        executable(self.temp_path / "bin" / "flock", "exit 1\n")
        result = run(script, env)
        assert result.returncode == 0, result.stderr
        assert "already running" in result.stdout
        assert "this run took no action" in result.stdout
        assert "next timer tick" not in result.stdout
        assert not (state / "tv-installed-sha").exists()
        assert not (self.temp_path / "calls").exists()

    def test_on_demand_contract_disables_automatic_triggers(self):
        root = SOURCE.parents[1]
        service = (root / "deploy/systemd/gway-webos-auto-deploy.service").read_text()
        assert not (root / "deploy/systemd/gway-webos-auto-deploy.timer").exists()
        workflow = (root / ".github/workflows/webos-tv-deploy.yml").read_text()
        composition = (root / "ansible/roles/gway_remote/tasks/appliance-auxiliary.yml").read_text()
        assert "ansible.builtin.import_tasks: auxiliary-webos.yml" in composition
        tasks = (root / "ansible/roles/gway_remote/tasks/auxiliary-webos.yml").read_text()
        assert "User={{ gway_remote_runner_user }}" in service
        assert "ExecStart={{ gway_remote_install_root }}/scripts/deploy-webos-tv.sh" in service
        assert "OnCalendar=" not in tasks
        assert "gway-webos-auto-deploy.timer" in tasks
        assert "ansible_hostname | default('')) in gway_remote_controller_hosts" in tasks
        assert "workflow_dispatch:" in workflow
        assert "workflow_run:" not in workflow
        assert "schedule:" not in workflow
        import yaml
        parsed = yaml.safe_load(tasks)
        retirement = next(t for t in parsed if t["name"] ==
                          "Retire repository-owned gway-001 webOS retry timer")
        assert "gway_webos_timer.stat.exists | default(false)" in retirement["when"]
        guard, query, effective, stop, remove, reload = retirement["block"]
        rules = guard["ansible.builtin.assert"]["that"]
        assert "gway_webos_timer.stat.isreg | default(false)" in rules
        assert "gway_webos_timer.stat.uid == 0" in rules
        assert "gway_webos_timer.stat.mode == '0644'" in rules
        assert any("stat.checksum" in rule for rule in rules)
        assert query["changed_when"] is False
        assert query["check_mode"] is False
        assert "'DropInPaths=' in gway_webos_timer_unit.stdout_lines" in effective["ansible.builtin.assert"]["that"]
        assert stop["ansible.builtin.systemd"] == {
            "name": "gway-webos-auto-deploy.timer", "state": "stopped", "enabled": False}
        assert remove["ansible.builtin.file"] == {
            "path": "/etc/systemd/system/gway-webos-auto-deploy.timer", "state": "absent"}
        assert reload["ansible.builtin.systemd"]["daemon_reload"] is True
        installed = [t["ansible.builtin.template"]["dest"] for t in parsed
                     if "ansible.builtin.template" in t]
        assert "/etc/systemd/system/gway-webos-auto-deploy.service" in installed
        assert "/etc/systemd/system/gway-webos-auto-deploy.timer" not in installed

    def test_missing_or_failed_exact_sha_ci_never_runs_any_deployment(self):
        tmp_path = self.temp_path
        script, state, env = fixture(tmp_path)
        env["MOCK_CI_STATE"] = "completed:failure"
        result = run(script, env)
        assert result.returncode == 0
        assert "CI not successful" in result.stdout
        assert "no deployment performed" in result.stdout
        assert "Run again manually after CI passes" in result.stdout
        assert not state.exists()
        assert not (tmp_path / "calls").exists()

