"""Create an artifact-safe report bundle from local appliance state."""
import json
from pathlib import Path

from .attempts import DEFAULT_DIR
from .logs import artifact, export_log, matches_attempt, sanitize
from .status import status
from .diagnostics import diagnose_snapshot as diagnose


def bundle(destination, directory=DEFAULT_DIR, probe=None):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    report = status(directory, for_report=True, **({"probe": probe} if probe is not None else {}))
    snippets = {}
    public = {**report, "components": []}
    logs = destination / "logs"
    logs.mkdir(exist_ok=True)
    for component in report["components"]:
        entry = dict(component)
        if entry.get("error"):
            entry["error"] = sanitize(str(entry["error"]))[:500]
        name = entry["name"]
        filename = entry.get("log")
        entry["log"] = None
        if matches_attempt(filename, name, entry.get("attempted_sha")):
            folder = Path(directory) / "logs"
            source = artifact(folder, filename)
            # The failure tail is published atomically even on interruption.
            # A legacy file for an unfinished attempt may still be growing.
            closed = entry["installation"] in ("installed", "failed") or source.parent == folder / "failures"
            if closed and not folder.is_symlink() and source.is_file() and not source.is_symlink():
                try:
                    text = export_log(source, logs / filename)
                except FileNotFoundError:
                    # Concurrent rotation can retire this exact log. Never substitute another.
                    if source.exists():
                        raise
                else:
                    entry["log"] = filename
                    snippets[name] = "\n".join(text.splitlines()[-30:])
        public["components"].append(entry)
    (destination / "status.json").write_text(json.dumps(public, indent=2) + "\n", encoding="utf-8")
    # Every workflow report also carries automatic generic troubleshooting evidence.
    diagnostics = diagnose(public, snippets.get, concurrent_report=True)
    (destination / "diagnostics.json").write_text(json.dumps(diagnostics, indent=2) + "\n", encoding="utf-8")
    (destination / "summary.json").write_text(json.dumps({
        "schema": "gway-remote/report/v1", "node": public["node"],
        "checked_at": public["checked_at"],
        "components": public["components"],
    }, indent=2) + "\n", encoding="utf-8")
    lines = ["## Gway Remote appliance report", "",
             "| Component | Attempted SHA | Installed SHA | Installation | Health | Log |",
             "| --- | --- | --- | --- | --- | --- |"]
    for item in public["components"]:
        sha = (item["attempted_sha"] or "unknown")[:12]
        installed = (item.get("installed_sha") or "unknown")[:12]
        log = item.get("log")
        log_label = "included" if log and (logs / log).exists() else "none"
        lines.append(f'| {item["name"]} | {sha} | {installed} | {item["installation"]} | '
                     f'{item["health"]} | {log_label} |')
    lines.extend(["", "Installed SHA is independently observed where possible; unknown means no verified release evidence.",
                  "Download the workflow artifact for sanitized installation logs.", ""])
    markdown = "\n".join(lines)
    (destination / "summary.md").write_text(markdown, encoding="utf-8")
    return markdown
