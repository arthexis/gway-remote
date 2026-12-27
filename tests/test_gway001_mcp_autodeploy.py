"""Guard the gway-001 isolated MCP deployment wiring."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_backend_workflow_converges_isolated_mcp():
    workflow = (ROOT / "scripts/deploy-backend-local.sh").read_text()
    # #1083 moved convergence into the Python process holding the lock.
    source = workflow.split("python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    statements = ast.parse(source).body
    expected = ast.parse(
        'run("ansible-playbook", "ansible/playbooks/gway001-mcp-runtime.yml", '
        '"-i", "localhost,", "-c", "local", "-e", "mcp_target_sha=" + os.environ["GITHUB_SHA"])'
    ).body[0]
    assert ast.dump(statements[-1]) == ast.dump(expected)
    # The offline wrapper test verifies ordering, failure and lock lifetime.


def test_mcp_playbook_is_revision_pinned_and_rolls_back():
    playbook = (ROOT / "ansible/playbooks/gway001-mcp-runtime.yml").read_text()
    assert "lookup('pipe', 'hostname -s') == 'gway-001'" in playbook
    assert "mcp_target_sha is match('^[0-9a-f]{40}$')" in playbook
    assert "scripts/stage-mcp-runtime.py" in playbook
    assert "--local-converge" in playbook
    assert "Restore previous immutable release pointer" not in playbook
    assert "is-active, --quiet, gway-remote-mcp.service" in playbook
