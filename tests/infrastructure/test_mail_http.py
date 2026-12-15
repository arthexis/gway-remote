import hashlib
import json
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from unittest.mock import Mock

from gway_remote.mail_http import server
from gway_remote.mail_service import MailPolicy, MailService


class TransportTests(unittest.TestCase):
    def test_mutual_tls_and_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)

            def openssl(*args):
                subprocess.run(["openssl", *args], cwd=p, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=fixture-ca", "-keyout", "ca.key", "-out", "ca.crt")
            for name in ("localhost", "client", "unregistered"):
                openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN="+name,
                        "-keyout", name+".key", "-out", name+".csr")
                openssl("x509", "-req", "-in", name+".csr", "-CA", "ca.crt", "-CAkey",
                        "ca.key", "-CAcreateserial", "-days", "1", "-out", name+".crt")
            fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert((p/"client.crt").read_text())).hexdigest()
            send = Mock(return_value=True)
            policy = MailPolicy("from@example.invalid", frozenset({"to@example.invalid"}),
                                frozenset({"recovery"}))
            service = MailService(p/"receipts.db", {"fixture": policy}, send, clock=lambda: 1000)
            with server(("127.0.0.1", 0), service, {fingerprint: "fixture"},
                        certfile=p/"localhost.crt", keyfile=p/"localhost.key", cafile=p/"ca.crt") as httpd:
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                try:
                    url = f"https://localhost:{httpd.server_port}/v1/mail"
                    data = json.dumps(dict(schema=1, request_id="a"*32, purpose="recovery",
                                           recipient="to@example.invalid", subject="Fixture",
                                           body="fixture-only", expires_at=1100)).encode()
                    req = Request(url, data=data, headers={"Content-Type": "application/json"})
                    for name in ("unregistered", "client"):
                        context = ssl.create_default_context(cafile=p/"ca.crt")
                        context.load_cert_chain(p/(name+".crt"), p/(name+".key"))
                        if name == "unregistered":
                            with self.assertRaises(HTTPError) as denied:
                                urlopen(req, context=context, timeout=5)
                            self.assertEqual(denied.exception.code, 403)
                        else:
                            with urlopen(req, context=context, timeout=5) as response:
                                self.assertEqual(json.load(response)["state"], "accepted")
                            with urlopen(url+"/"+"a"*32, context=context, timeout=5) as response:
                                self.assertEqual(json.load(response)["state"], "accepted")
                    send.assert_called_once()
                finally:
                    httpd.shutdown()
                    thread.join(timeout=5)
