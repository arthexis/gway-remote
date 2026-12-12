"""Local authenticated SMTP adapter; no credential distribution."""
import smtplib
import ssl
from email.message import EmailMessage


def smtp_sender(host, port, username, password, *, implicit_tls):
    def send(sender, recipient, subject, body):
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = recipient
        msg["Subject"] = subject
        msg.set_content(body)
        context = ssl.create_default_context()
        if implicit_tls:
            client = smtplib.SMTP_SSL(host, port, timeout=10, context=context)
        else:
            client = smtplib.SMTP(host, port, timeout=10)
        try:
            if not implicit_tls:
                client.starttls(context=context)
            client.login(username, password)
            return not client.send_message(msg, from_addr=sender, to_addrs=[recipient])
        finally:
            client.close()
    return send
