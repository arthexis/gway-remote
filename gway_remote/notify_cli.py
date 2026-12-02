"""Queue an explicitly authorized Android notification via Activity Feed."""
import argparse

from .activity_feed_cli import main as feed_main

EVENT_TYPE = "notification.requested"
CATEGORY = "notification"


def main(argv=None, *, enqueue=feed_main):
    parser = argparse.ArgumentParser(
        prog="gway-remote notify",
        description="Queue an Android notification and Activity Feed entry.")
    parser.add_argument("title")
    parser.add_argument("--message")
    parser.add_argument("--severity", choices=("info", "success", "warning", "error"), default="info")
    parser.add_argument("--id", help="Stable event ID; requires --time")
    parser.add_argument("--time", help="Stable ISO-8601 event time")
    args = parser.parse_args(argv)
    options = ["--type=" + EVENT_TYPE, "--category=" + CATEGORY,
               "--severity=" + args.severity]
    for name in ("message", "id", "time"):
        value = getattr(args, name)
        if value is not None:
            options.append("--" + ("summary" if name == "message" else name) + "=" + value)
    # Reuse private producer configuration, strict validation and durable outbox.
    # Never expand the grant, issue credentials, or bypass the normal flusher.
    return enqueue(options + ["--", args.title])
