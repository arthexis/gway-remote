"""Queue an explicitly authorized Android notification via Activity Feed."""
import argparse
import json
import sys
import subprocess

from .activity_feed_cli import CONFIG, load_config, read_private, main as feed_main

EVENT_TYPE = "notification.requested"
CATEGORY = "notification"


def wake_mud_watch_flusher():
    # Optional and best-effort: a failed wake must not cause a successfully
    # queued notification to be submitted again. The existing timer retries.
    try:
        if read_private(CONFIG.parent / "mud-watch-fast-flush.enabled", 16).strip() != b"enabled":
            return
        if load_config().get("node") != "gway-001":
            return
        subprocess.run(["/usr/bin/systemctl", "--user", "start", "--no-block", "gway-activity-feed.service"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=1, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def main(argv=None, *, enqueue=feed_main, request_client=None):
    parser = argparse.ArgumentParser(
        prog="gway-remote notify",
        description="Queue an Android notification and Activity Feed entry.")
    parser.add_argument("title")
    parser.add_argument("--message")
    parser.add_argument("--severity", choices=("info", "success", "warning", "error"), default="info")
    parser.add_argument("--id", help="Stable event ID; requires --time")
    parser.add_argument("--time", help="Stable ISO-8601 event time")
    parser.add_argument("--request", action="store_true", help="Create a private operator request")
    parser.add_argument("--task-id")
    parser.add_argument("--choice", action="append", default=[], metavar="ID:LABEL")
    parser.add_argument("--multiple", action="store_true")
    parser.add_argument("--allow-text", action="store_true")
    expiry = parser.add_mutually_exclusive_group()
    expiry.add_argument("--expires")
    expiry.add_argument("--expires-at")
    parser.add_argument("--wait", nargs="?", type=int, const=300, metavar="SECONDS")
    args = parser.parse_args(argv)
    interactive = (args.request or args.task_id is not None or args.choice or args.multiple
                   or args.allow_text or args.expires is not None or args.expires_at is not None
                   or args.wait is not None)
    if interactive:
        if not args.task_id or not args.message or args.time is not None or args.severity != "info":
            parser.error("operator requests require --message and --task-id; --time and severity are feed-only")
        from .operator_requests_cli import submit
        from .operator_requests_client import RequestClient, RequestClientError, load_config
        try:
            client = request_client if request_client is not None else RequestClient(load_config())
            result = submit(args, client)
            print(json.dumps(result, ensure_ascii=True), flush=True)
            if args.wait is not None:
                return {"answered": 0, "pending": 2, "expired": 3, "cancelled": 3}[result["state"]]
            return 0
        except RequestClientError as exc:
            print(f"operator request failed: HTTP {exc.status}", file=sys.stderr)
        except (OSError, ValueError, TypeError, RuntimeError, RecursionError):
            print("operator request unavailable or invalid; reconcile the same ID before retrying", file=sys.stderr)
        return 1
    options = ["--type=" + EVENT_TYPE, "--category=" + CATEGORY,
               "--severity=" + args.severity]
    for name in ("message", "id", "time"):
        value = getattr(args, name)
        if value is not None:
            options.append("--" + ("summary" if name == "message" else name) + "=" + value)
    # Reuse private producer configuration, strict validation and durable outbox.
    # Never expand the grant, issue credentials, or bypass the normal flusher.
    result = enqueue(options + ["--", args.title])
    if result == 0 and args.title == "MUD watch":
        wake_mud_watch_flusher()
    return result
