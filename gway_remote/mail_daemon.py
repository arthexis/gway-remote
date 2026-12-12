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
    if smtp["security"] not in {"ssl", "starttls"}:
        raise SystemExit("TLS required")
    # Standard service-local SMTP settings, no secret lookup through MCP.
    sender = smtp_sender(smtp["host"], smtp["port"], os.environ["GWAY_MAIL_SMTP_USER"],
                         os.environ["GWAY_MAIL_SMTP_PASSWORD"], implicit_tls=smtp["security"] == "ssl")
    os.umask(0o077)
    svc = MailService("/var/lib/gway-mail/receipts.sqlite3", policies, sender)
    with server((cfg["bind"], cfg["port"]), svc, certificates,
                certfile="/etc/gway-mail/server.crt", keyfile="/etc/gway-mail/server.key",
                cafile="/etc/gway-mail/client-ca.crt") as httpd:
        httpd.serve_forever()


if __name__ == "__main__":
    main()
