"""Operator request CLI; no automatic shell execution or credential provisioning."""
import argparse
import json
import sys
import uuid

from .operator_requests_client import CONFIG, RequestClient, RequestClientError, expiry, load_config, existing_feed_config
from .operator_requests import validate_request


def add_create_options(parser):
    parser.add_argument("--message", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--choice", action="append", default=[], metavar="ID:LABEL")
    parser.add_argument("--multiple", action="store_true")
    parser.add_argument("--allow-text", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--expires", metavar="DURATION")
    group.add_argument("--expires-at", metavar="RFC3339")
    parser.add_argument("--id", help="Stable request ID (requires --expires-at)")
    parser.add_argument("--wait", nargs="?", type=int, const=300, metavar="SECONDS",
                        help="Bounded local wait (default 300, maximum 3600)")


def request_from_args(args):
    if args.id is not None and args.expires_at is None:
        raise ValueError("explicit request ID requires absolute expiration")
    choices = []
    for item in args.choice:
        key, sep, label = item.partition(":")
        if not sep:
            raise ValueError("choice requires ID:LABEL")
        choices.append({"id": key, "label": label})
    return validate_request({
        "id": args.id or uuid.uuid4().hex, "task_id": args.task_id,
        "title": args.title, "question": args.message, "choices": choices,
        "multiple": args.multiple, "allow_text": args.allow_text,
        "expires_at": args.expires_at or expiry(args.expires or "1h")})


def submit(args, client):
    request = request_from_args(args)
    if args.wait is not None and not 1 <= args.wait <= 3600:
        raise ValueError("invalid wait")
    # Retain retry identifiers even if the POST committed but its reply was lost.
    print(json.dumps({"request_id": request["id"], "expires_at": request["expires_at"]}),
          file=sys.stderr, flush=True)
    record = client.create(request)
    if args.wait is not None and record["state"] == "pending":
        record = client.wait(request["id"], args.wait)
    return record


def main(argv=None, *, config_path=CONFIG, client_factory=RequestClient):
    parser = argparse.ArgumentParser(prog="gway-remote request",
                                     description="Private operator questions and replies")
    parser.add_argument("--config", default=str(config_path), help="Private role-specific request configuration")
    parser.add_argument("--local-reply", action="store_true", help="Use existing local Feed identity for permitted own-question replies")
    subs = parser.add_subparsers(dest="command", required=True)
    create = subs.add_parser("create")
    create.add_argument("title")
    add_create_options(create)
    for name in ("get", "cancel", "wait", "answer"):
        command = subs.add_parser(name)
        command.add_argument("request_id")
        if name == "wait":
            command.add_argument("--seconds", type=int, default=300)
        if name == "answer":
            command.add_argument("--id", required=True, help="Stable answer receipt ID")
            command.add_argument("--select", action="append", default=[])
            command.add_argument("--text")
    pending = subs.add_parser("pending")
    pending.add_argument("--after", type=int, default=0)
    pending.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)
    try:
        if args.local_reply:
            if args.command not in ("get", "pending", "answer") or args.config != str(config_path):
                raise ValueError("local reply is limited to get, pending and answer")
            config = existing_feed_config(role="responder")
        else:
            config = load_config(args.config)
        client = client_factory(config)
        if args.command == "create":
            result = submit(args, client)
        elif args.command == "get":
            result = client.get(args.request_id)
        elif args.command == "cancel":
            result = client.cancel(args.request_id)
        elif args.command == "wait":
            result = client.wait(args.request_id, args.seconds)
        elif args.command == "pending":
            result = client.pending(after=args.after, limit=args.limit)
        else:
            result = client.answer(args.request_id, {"id": args.id, "selected": args.select,
                                                     "text": args.text})
        print(json.dumps(result, ensure_ascii=True), flush=True)
        if args.command == "wait" or (args.command == "create" and args.wait is not None):
            return {"answered": 0, "pending": 2, "expired": 3, "cancelled": 3}[result["state"]]
        return 0
    except RequestClientError as exc:
        print(f"operator request failed: HTTP {exc.status}", file=sys.stderr)
    except (OSError, ValueError, TypeError, RuntimeError, RecursionError):
        print("operator request unavailable or invalid; reconcile the same ID before retrying",
              file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
