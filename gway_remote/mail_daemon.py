"""Opt-in service entrypoint; all configuration is operator-provisioned."""
import json
import os
from pathlib import Path
import stat

from .mail_http import server
from .mail_service import MailPolicy, MailService
from .mail_smtp import smtp_sender


def main():
    if os.environ.get("GWAY_MAIL_ENABLED") != "1":
        raise SystemExit("Mail service disabled")
    path = Path("/etc/gway-mail/policy.json")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise SystemExit("Untrusted policy")
    cfg = json.loads(path.read_text())
    if set(cfg) != {"schema", "bind", "port", "clients", "smtp"} or cfg["schema"] != 1:
        raise SystemExit("Invalid policy")
    if cfg["bind"] != "127.0.0.1":
        raise SystemExit("Mail listener must remain loopback-only")
    policies, certificates = {}, {}
    for principal, row in cfg["clients"].items():
        if set(row) != {"fingerprint", "sender", "recipients", "purposes", "hourly_limit"}:
            raise SystemExit("Invalid client policy")
        limit = row["hourly_limit"]
        fingerprint = row["fingerprint"]
        if (not isinstance(limit, int) or not 1 <= limit <= 100
                or not isinstance(fingerprint, str) or len(fingerprint) != 64
                or fingerprint in certificates or not row["recipients"] or not row["purposes"]):
            raise SystemExit("Invalid client policy")
        certificates[fingerprint] = principal
        policies[principal] = MailPolicy(row["sender"], frozenset(row["recipients"]),
                                        frozenset(row["purposes"]), limit)
    smtp = cfg["smtp"]
    if smtp != {"source": "bastion-runtime"}:
        raise SystemExit("Unsupported local SMTP profile")
    # The existing local service environment is loaded by systemd.
    # Never return, serialize or copy it to the client.
    user = os.environ.get("EMAIL_HOST_USER", "")
    host = os.environ.get("EMAIL_HOST", "")
    password = os.environ.get("EMAIL_HOST_PASSWORD", "")
    ssl_enabled = os.environ.get("EMAIL_USE_SSL") == "true"
    tls_enabled = os.environ.get("EMAIL_USE_TLS") == "true"
    if (not user or not host or not password or ssl_enabled == tls_enabled
            or any(policy.sender != user for policy in policies.values())):
        raise SystemExit("Local SMTP identity unavailable or policy mismatch")
    sender = smtp_sender(host, int(os.environ["EMAIL_PORT"]), user, password,
                         implicit_tls=ssl_enabled)
    os.umask(0o077)
    svc = MailService("/var/lib/gway-mail/receipts.sqlite3", policies, sender)
    with server((cfg["bind"], cfg["port"]), svc, certificates,
                certfile="/etc/gway-mail/server.crt", keyfile="/etc/gway-mail/server.key",
                cafile="/etc/gway-mail/client-ca.crt") as httpd:
        httpd.serve_forever()


if __name__ == "__main__":
    main()
