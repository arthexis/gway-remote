"""OAuth optional parameters and secret-free failure diagnostics, hermetic HTTP."""
import base64
import hashlib
import http.client
import json
import io
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
from gway_remote.mcp_link import LinkFlow, RESOURCE
from gway_remote import mcp_link_http

CLIENT = 'private-client'
CALLBACK = 'https://chatgpt.com/connector_platform_oauth_redirect'


class OAuthInteropTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.registry = BearerRegistry(Path(home.name) / 'registry.sqlite')
        self.flow = LinkFlow(self.registry, client_id=CLIENT, redirect_uri=CALLBACK)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), mcp_link_http.Handler)
        self.server.link = self.flow
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.verifier = 'v' * 43
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b'=').decode()
        self.params = dict(client_id=CLIENT, redirect_uri=CALLBACK, resource=RESOURCE,
                           response_type='code', code_challenge=challenge,
                           code_challenge_method='S256', state='private-state', scope='gway:read')

    def request(self, method, path, data=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            conn.request(method, path, body=data, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def authorize(self, params):
        return self.request('GET', '/oauth/authorize?' + urlencode(params))

    def exchange(self, changes=None):
        session, _ = self.flow.begin(**self.params)
        dest = self.flow.connect(session, self.flow.pending[session][0], self.registry.issue())
        code = parse_qs(urlsplit(dest).query)['code'][0]
        values = dict(client_id=CLIENT, redirect_uri=CALLBACK, resource=RESOURCE,
                      grant_type='authorization_code', code=code, code_verifier=self.verifier)
        values.update(changes or {})
        return self.request('POST', '/oauth/token', urlencode(values),
                            {'Content-Type': 'application/x-www-form-urlencoded'})

    def test_android_link_is_opt_in_and_codes_are_bound_to_each_client(self):
        from gway_remote.mcp_link import ANDROID_CLIENT, ANDROID_REDIRECT, ANDROID_CONNECT
        params = dict(self.params, client_id=ANDROID_CLIENT, redirect_uri=ANDROID_REDIRECT)
        denied, _, _ = self.authorize(params)
        self.assertEqual(denied, 400)
        self.server.android_link = LinkFlow(self.registry, client_id=ANDROID_CLIENT, redirect_uri=ANDROID_REDIRECT)
        status, headers, page = self.authorize(params)
        self.assertEqual(status, 200)
        self.assertIn(b"action='/connect/android'", page)
        self.assertIn("Path=/connect/android;", headers["Set-Cookie"])
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        session = cookie.split("=", 1)[1]
        csrf = self.server.android_link.pending[session][0]
        payload = urlencode({"csrf": csrf, "bearer": self.registry.issue()})
        form = {"Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie}
        wrong, _, _ = self.request("POST", "/connect", payload, form)
        self.assertEqual(wrong, 403)
        status, _, page = self.request("POST", ANDROID_CONNECT, payload, form)
        self.assertEqual(status, 200)
        import html
        import re
        destination = html.unescape(re.search(rb"content='0;url=([^']+)'", page)[1].decode())
        code = parse_qs(urlsplit(destination).query)["code"][0]
        exchange = dict(client_id=CLIENT, redirect_uri=CALLBACK, resource=RESOURCE,
                        grant_type="authorization_code", code=code, code_verifier=self.verifier)
        token_form = {"Content-Type": "application/x-www-form-urlencoded"}
        wrong, _, _ = self.request("POST", "/oauth/token", urlencode(exchange), token_form)
        self.assertEqual(wrong, 400)
        exchange.update(client_id=ANDROID_CLIENT, redirect_uri=ANDROID_REDIRECT)
        good, _, response = self.request("POST", "/oauth/token", urlencode(exchange), token_form)
        self.assertEqual(good, 200)
        self.assertEqual(json.loads(response)["scope"], "gway:execute")
        repeat, _, _ = self.request("POST", "/oauth/token", urlencode(exchange), token_form)
        self.assertEqual(repeat, 400)
        status, _, response = self.request("GET", "/oauth/android/callback?" + urlencode({"code": code}))
        self.assertEqual(status, 200)
        self.assertNotIn(code.encode(), response)

    def test_authorization_ignores_extension_and_empty_parameters(self):
        for extra in ({'prompt': 'consent', 'login_hint': 'opaque-private@example.invalid'},
                      {'client_secret': '', 'extension': ''}):
            with self.subTest(extra=tuple(extra)):
                status, headers, body = self.authorize({**self.params, **extra})
                self.assertEqual(status, 200)
                self.assertIn('Set-Cookie', headers)
                self.assertIn(b'type=\'password\'', body)

    def test_omitted_or_empty_scope_defaults_only_to_registered_read_scope(self):
        for scope in (None, ''):
            params = {k: v for k, v in self.params.items() if k != 'scope'}
            if scope is not None:
                params['scope'] = scope
            with self.subTest(scope=scope):
                self.assertEqual(self.authorize(params)[0], 200)
        status, headers, _ = self.authorize({**self.params, 'scope': 'gway:submit', 'prompt': 'consent'})
        self.assertEqual(status, 303)
        self.assertEqual(parse_qs(urlsplit(headers['Location']).query)['error'], ['invalid_scope'])

    def test_token_ignores_extensions_and_blank_client_secret(self):
        status, _, body = self.exchange({'client_secret': '', 'extension': 'opaque-private'})
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload['scope'], 'gway:execute')
        self.assertTrue(BearerVerifier(self.registry.path).verify(payload['access_token']))

    def test_nonempty_secret_is_not_silently_treated_as_authenticated(self):
        status, _, body = self.exchange({'client_secret': 'unstored-secret'})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {'error': 'invalid_client'})

    def test_real_http_diagnostics_never_contain_request_or_credentials(self):
        output = io.StringIO()
        proof = self.registry.issue()
        state = 'sensitive-state-sentinel'
        with patch('sys.stderr', output), patch.object(mcp_link_http, 'AUDIT', mcp_link_http.OAuthAudit()), patch.dict('os.environ', {'GWAY_MCP_OAUTH_DIAGNOSTICS': '1'}):
            status, headers, _ = self.authorize({**self.params, 'state': state, 'login_hint': 'private-hint-sentinel'})
            self.assertEqual(status, 200)
            cookie = headers['Set-Cookie'].split(';', 1)[0]
            session = cookie.split('=', 1)[1]
            csrf = self.flow.pending[session][0]
            status, headers, _ = self.request('POST', '/connect', urlencode({'csrf': csrf, 'bearer': proof}),
                                             {'Content-Type': 'application/x-www-form-urlencoded', 'Cookie': cookie})
            self.assertEqual(status, 200)
            self.assertIn(b"Returning to ChatGPT", _)
            import re
            callback = re.search(rb"href='([^']+)'", _).group(1).decode().replace("&amp;", "&")
            code = parse_qs(urlsplit(callback).query)['code'][0]
            form = dict(client_id=CLIENT, redirect_uri=CALLBACK, resource=RESOURCE,
                        grant_type='authorization_code', code=code, code_verifier=self.verifier, client_secret='')
            status, _, body = self.request('POST', '/oauth/token', urlencode(form),
                                            {'Content-Type': 'application/x-www-form-urlencoded'})
            self.assertEqual(status, 200)
            access = json.loads(body)['access_token']
            self.assertEqual(self.authorize({**self.params, 'client_id': 'private-attacker-sentinel'})[0], 400)
        logs = output.getvalue()
        for private in (proof, state, session, csrf, code, access, self.verifier,
                        'private-hint-sentinel', 'private-attacker-sentinel', CLIENT, CALLBACK, RESOURCE):
            self.assertNotIn(private, logs)
        records = [json.loads(line) for line in logs.splitlines()]
        self.assertEqual([(r['phase'], r['reason'], r['status']) for r in records],
                         [('authorize', 'page', 200), ('connect', 'code', 200),
                          ('token', 'issued', 200), ('authorize', 'invalid_client', 400)])
        self.assertFalse(records[-1]['client_match'])
        self.assertTrue(records[-1]['redirect_match'])

    def test_optional_parameters_do_not_bypass_client_binding_or_duplicates(self):
        for change in ({'client_id': 'other'}, {'redirect_uri': 'https://evil.invalid/cb'},
                       {'resource': 'https://evil.invalid/mcp'}, {'code_challenge_method': 'plain'}):
            with self.subTest(change=tuple(change)):
                self.assertNotEqual(self.authorize({**self.params, **change, 'prompt': 'consent'})[0], 200)
        self.assertEqual(self.authorize([*self.params.items(), ('scope', 'gway:submit')])[0], 400)
        status, _, _ = self.request('POST', '/oauth/token', 'code=a&code=b',
                                   {'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(status, 400)

    def test_scope_and_pkce_failures_are_distinct_and_redacted(self):
        output = io.StringIO()
        cases = [({'scope': 'private-invalid-scope'}, 'invalid_scope', 'invalid_scope'),
                 ({'code_challenge': 'private-short-challenge'}, 'invalid_pkce', 'invalid_request'),
                 ({'code_challenge': '!' * 43}, 'invalid_pkce', 'invalid_request')]
        with patch('sys.stderr', output), patch.object(mcp_link_http, 'AUDIT', mcp_link_http.OAuthAudit()), patch.dict('os.environ', {'GWAY_MCP_OAUTH_DIAGNOSTICS': '1'}):
            for changes, _, expected_error in cases:
                status, headers, _ = self.authorize({**self.params, **changes})
                self.assertEqual(status, 303)
                self.assertEqual(parse_qs(urlsplit(headers['Location']).query)['error'], [expected_error])
        records = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([r['reason'] for r in records], [case[1] for case in cases])
        self.assertNotIn('private-invalid-scope', output.getvalue())
        self.assertNotIn('private-short-challenge', output.getvalue())
        self.assertEqual(self.flow.pending, {})

    def test_both_advertised_scopes_require_explicit_execute_consent(self):
        for scope in ('gway:read gway:execute', 'gway:execute gway:read'):
            with self.subTest(scope=scope):
                status, headers, page = self.authorize({**self.params, 'scope': scope})
                self.assertEqual(status, 200)
                self.assertIn(b"value='gway:read' checked", page)
                cookie = headers['Set-Cookie'].split(';', 1)[0]
                session = cookie.split('=', 1)[1]
                csrf = self.flow.pending[session][0]
                proof = self.registry.issue_combined(operator_approved=True)
                body = urlencode({'csrf': csrf, 'bearer': proof, 'scope': 'gway:execute'})
                status, _, page = self.request('POST', '/connect', body,
                    {'Content-Type': 'application/x-www-form-urlencoded', 'Cookie': cookie})
                self.assertEqual(status, 200)
                self.assertIn(b'Returning to ChatGPT', page)
                self.assertEqual(next(reversed(self.flow.codes.values()))[3], 'gway:execute')
                import html
                import re
                callback = html.unescape(re.search(rb"href='([^']+)'", page).group(1).decode())
                code = parse_qs(urlsplit(callback).query)['code'][0]
                result = self.flow.redeem(client_id=CLIENT, code=code, redirect_uri=CALLBACK,
                                          code_verifier=self.verifier, grant_type='authorization_code', resource=RESOURCE)
                self.assertEqual(result['scope'], 'gway:execute')
                self.assertTrue(BearerVerifier(self.registry.path).verify(result['access_token'], required_scope='gway:execute'))
                refreshed = self.flow.refresh(client_id=CLIENT, refresh_token=result['refresh_token'],
                                              grant_type='refresh_token', resource=RESOURCE)
                self.assertEqual(refreshed['scope'], 'gway:execute')

                status, headers, _ = self.authorize({**self.params, 'scope': scope})
                self.assertEqual(status, 200)
                cookie = headers['Set-Cookie'].split(';', 1)[0]
                session = cookie.split('=', 1)[1]
                body = urlencode({'csrf': self.flow.pending[session][0], 'bearer': proof})
                status, _, _ = self.request('POST', '/connect', body,
                    {'Content-Type': 'application/x-www-form-urlencoded', 'Cookie': cookie})
                self.assertEqual(status, 200)
                self.assertEqual(next(reversed(self.flow.codes.values()))[3], 'gway:read')

    def test_unified_operator_http_connect_has_no_scope_picker(self):
        import html
        import re

        anchor = self.registry.issue(scope="gway:execute", operator_approved=True)
        root = anchor.split("_", 2)[1]
        self.registry.initialize_operator(principal=root, passkey_principal="admin",
                                          operator_approved=True)
        proof = self.registry.issue_operator(operator_approved=True)
        status, headers, page = self.authorize({**self.params, "scope": "gway:read gway:execute"})
        self.assertEqual(status, 200)
        self.assertNotIn(b"name='scope'", page)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        session = cookie.split("=", 1)[1]
        form = {"Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie}
        status, _, page = self.request("POST", "/connect",
            urlencode({"csrf": self.flow.pending[session][0], "bearer": proof}), form)
        self.assertEqual(status, 200)
        self.assertNotIn(proof.encode(), page)
        callback = html.unescape(re.search(rb"href='([^']+)'", page).group(1).decode())
        code = parse_qs(urlsplit(callback).query)["code"][0]
        exchange = dict(client_id=CLIENT, redirect_uri=CALLBACK, resource=RESOURCE,
                        grant_type="authorization_code", code=code, code_verifier=self.verifier)
        status, _, body = self.request("POST", "/oauth/token", urlencode(exchange),
                                      {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["scope"], "gway:execute")
        verifier = BearerVerifier(self.registry.path)
        self.assertEqual(verifier.federated_principal(result["access_token"], scope="read"), root)
        self.assertEqual(verifier.execution_principal(result["access_token"]), root)

    def test_unknown_scopes_are_denied_without_logging_their_values(self):
        output = io.StringIO()
        with patch('sys.stderr', output), patch.object(mcp_link_http, 'AUDIT', mcp_link_http.OAuthAudit()), patch.dict('os.environ', {'GWAY_MCP_OAUTH_DIAGNOSTICS': '1'}):
            status, _, _ = self.authorize({**self.params, 'scope': 'gway:read private-unknown-scope'})
        self.assertEqual(status, 303)
        record = json.loads(output.getvalue())
        self.assertEqual(record['reason'], 'invalid_scope')
        self.assertTrue(record['scope_read_present'])
        self.assertTrue(record['scope_unknown_present'])
        self.assertNotIn('private-unknown-scope', output.getvalue())


class OAuthAuditTests(unittest.TestCase):
    def test_diagnostics_schema_rejects_request_text_and_limits_volume(self):
        output = io.StringIO()
        audit = mcp_link_http.OAuthAudit()
        with patch.dict('os.environ', {'GWAY_MCP_OAUTH_DIAGNOSTICS': '1'}), patch('sys.stderr', output), patch('gway_remote.mcp_link_http.time.monotonic', return_value=100):
            audit.emit('caller-controlled-phase', 'caller-controlled-reason', 400)
            for _ in range(200):
                audit.emit('authorize', 'invalid_client', 400,
                           {'client_match': False, 'redirect_match': True, 'scope_read': 'private-value',
                            'private-parameter-name': 'private-token'})
        records = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(records), 61)
        self.assertEqual(records[-1]['reason'], 'rate_limited')
        self.assertFalse(records[0]['client_match'])
        self.assertTrue(records[0]['redirect_match'])
        self.assertNotIn('scope_read', records[0])
        self.assertNotIn('private', output.getvalue())
        self.assertTrue(all(len(line) < 512 for line in output.getvalue().splitlines()))

    def test_diagnostics_can_be_disabled(self):
        output = io.StringIO()
        with patch.dict('os.environ', {'GWAY_MCP_OAUTH_DIAGNOSTICS': '0'}), patch('sys.stderr', output):
            mcp_link_http.OAuthAudit().emit('token', 'issued', 200)
        self.assertEqual(output.getvalue(), '')


class UnifiedOperatorTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.registry = BearerRegistry(Path(home.name) / "registry.sqlite")
        self.verifier = BearerVerifier(self.registry.path)
        self.old_read = self.registry.issue()
        self.anchor = self.registry.issue(scope="gway:execute", operator_approved=True)
        self.root = self.anchor.split("_", 2)[1]
        self.flow = LinkFlow(self.registry, client_id=CLIENT, redirect_uri=CALLBACK)
        self.pkce = "v"*43
        self.challenge = base64.urlsafe_b64encode(
            hashlib.sha256(self.pkce.encode()).digest()).rstrip(b"=").decode()

    def initialize(self):
        self.registry.initialize_operator(principal=self.root, passkey_principal="owner",
                                          operator_approved=True)

    def begin(self, scope=None):
        return self.flow.begin(client_id=CLIENT, redirect_uri=CALLBACK, resource=RESOURCE,
                               response_type="code", code_challenge=self.challenge,
                               code_challenge_method="S256", state="fixture-state", scope=scope)

    def connect(self, token, scope=None, selected_scope=None):
        session, page = self.begin(scope)
        destination = self.flow.connect(session, self.flow.pending[session][0], token,
                                        selected_scope=selected_scope)
        code = parse_qs(urlsplit(destination).query)["code"][0]
        return self.flow.redeem(client_id=CLIENT, code=code, redirect_uri=CALLBACK,
                                code_verifier=self.pkce, grant_type="authorization_code",
                                resource=RESOURCE)

    def test_migration_upgrades_legacy_operator_but_not_machine_credentials(self):
        with self.assertRaises(PermissionError):
            self.registry.issue_operator()
        self.assertIsNone(self.registry.operator_identity())
        with self.assertRaises(PermissionError):
            self.registry.initialize_operator(principal=self.root, passkey_principal="owner")
        with self.assertRaises(ValueError):
            self.registry.initialize_operator(principal=self.old_read.split("_", 2)[1],
                                              passkey_principal="owner", operator_approved=True)
        feed = self.registry.issue(scope="gway:feed-publish", operator_approved=True)
        probe = self.registry.issue_health_probe(operator_approved=True)
        old_access = self.connect(self.old_read)
        self.initialize()
        with self.assertRaises(ValueError):
            self.initialize()
        self.assertTrue(self.verifier.verify(self.old_read))
        self.assertTrue(self.verifier.verify(self.old_read, required_scope="gway:execute"))
        self.assertTrue(self.verifier.verify(self.anchor, required_scope="gway:read"))
        refreshed = self.flow.refresh(client_id=CLIENT, refresh_token=old_access["refresh_token"],
                                      grant_type="refresh_token", resource=RESOURCE)
        self.assertEqual(refreshed["scope"], "gway:execute")
        self.assertTrue(self.verifier.verify(refreshed["access_token"], required_scope="gway:execute"))
        for legacy in (self.old_read, self.anchor, feed, probe,
                       self.registry.issue_combined(operator_approved=True)):
            with self.assertRaises(ValueError):
                self.connect(legacy)
        self.assertTrue(self.verifier.verify(feed, required_scope="gway:feed-publish"))
        self.assertTrue(self.verifier.verify(probe, required_scope="gway:health-probe"))
        self.assertFalse(self.verifier.verify(feed, required_scope="gway:execute"))
        self.assertFalse(self.verifier.verify(probe, required_scope="gway:execute"))

    def test_first_issue_automatically_adopts_unique_legacy_root_without_passkey(self):
        token = self.registry.issue_operator(operator_approved=True)
        self.assertEqual(self.registry.operator_identity(), (self.root, ""))
        self.assertEqual(self.verifier.execution_principal(token), self.root)
        replacement = self.registry.issue_operator(operator_approved=True)
        self.assertEqual(self.verifier.execution_principal(replacement), self.root)
        self.assertTrue(self.verifier.verify(self.old_read, required_scope="gway:execute"))
        self.assertTrue(self.verifier.verify(self.anchor, required_scope="gway:execute"))
        self.assertEqual(self.verifier.execution_principal(self.anchor), self.root)
        with self.assertRaises(ValueError):
            self.registry.issue_operator(operator_approved=True, adopt_existing_root=self.root)

    def test_fresh_registry_and_ambiguous_history(self):
        fresh = BearerRegistry(self.registry.path.with_name("fresh.sqlite"))
        first = fresh.issue_operator(operator_approved=True)
        identity = fresh.operator_identity()[0]
        self.assertEqual(BearerVerifier(fresh.path).execution_principal(first), identity)
        self.assertNotEqual(identity, first.split("_", 2)[1])
        other = self.registry.issue(scope="gway:execute", operator_approved=True)
        with self.assertRaisesRegex(ValueError, "operator_history_ambiguous"):
            self.registry.issue_operator(operator_approved=True)
        self.assertIsNone(self.registry.operator_identity())
        with self.assertRaises(ValueError):
            self.registry.issue_operator(operator_approved=True,
                                         adopt_existing_root=self.old_read.split("_", 2)[1])
        token = self.registry.issue_operator(operator_approved=True, adopt_existing_root=self.root)
        self.assertEqual(self.verifier.execution_principal(token), self.root)
        self.assertEqual(self.verifier.execution_principal(other), other.split("_", 2)[1])

    def test_migration_invalidates_unredeemed_legacy_consent_and_code(self):
        from gway_remote.mcp_bearer import COMBINED_SCOPE
        # Include the old combined proof so matching scope text alone cannot
        # substitute for a post-migration consent decision.
        combined = self.registry.issue_combined(operator_approved=True)
        old_session, _ = self.begin("gway:read")
        old_csrf = self.flow.pending[old_session][0]
        session, _ = self.begin("gway:execute")
        callback = self.flow.connect(session, self.flow.pending[session][0], combined)
        code = parse_qs(urlsplit(callback).query)["code"][0]
        self.assertEqual(next(iter(self.flow.codes.values()))[3], 'gway:execute')
        self.initialize()
        with self.assertRaises(ValueError):
            self.flow.connect(old_session, old_csrf, self.old_read)
        with self.assertRaises(ValueError):
            self.flow.redeem(client_id=CLIENT, code=code, redirect_uri=CALLBACK,
                             code_verifier=self.pkce, grant_type="authorization_code",
                             resource=RESOURCE)
        self.assertEqual(self.flow.codes, {})
        # Simulate initialization between the browser's mode check and the
        # registry's final token exchange. The write lock is the final fence.
        with self.assertRaises(ValueError):
            self.registry.issue_oauth_pair(
                parent_id=combined.split("_", 2)[1], scope=COMBINED_SCOPE,
                client_id=CLIENT, expected_operator_mode=False)
        with self.assertRaises(ValueError):
            self.registry.issue_oauth_pair(
                parent_id=combined.split("_", 2)[1], scope=COMBINED_SCOPE,
                client_id=CLIENT, expected_operator_mode=True)

    def test_one_operator_screen_and_rotation_stable_principal(self):
        from gway_remote.mcp_bearer import COMBINED_SCOPE
        self.initialize()
        with self.assertRaises(PermissionError):
            self.registry.issue_operator(operator_approved=True, passkey_principal="other")
        first = self.registry.issue_operator(operator_approved=True)
        second = self.registry.issue_operator(operator_approved=True, passkey_principal="owner")
        self.assertNotEqual(first, second)
        for scope in (None, "gway:read", "gway:execute", "gway:read gway:execute"):
            session, page = self.begin(scope)
            self.assertNotIn("name='scope'", page)
            self.assertIn("operator bearer", page)
            with self.assertRaises(ValueError):
                self.flow.connect(session, self.flow.pending[session][0], first,
                                  selected_scope="gway:read")
            result = self.connect(first, scope)
            self.assertEqual(result["scope"], "gway:execute")
            for s in ("read", "execute"):
                self.assertEqual(self.verifier.federated_principal(result["access_token"], scope=s), self.root)
        next_pair = self.connect(second)
        renewed = self.flow.refresh(client_id=CLIENT, refresh_token=next_pair["refresh_token"],
                                    grant_type="refresh_token", resource=RESOURCE)
        self.registry.revoke(first.split("_", 2)[1])
        self.registry.revoke(self.root)
        self.assertFalse(self.verifier.verify(first, required_scope="gway:execute"))
        self.assertFalse(self.verifier.verify(result["access_token"]))
        restarted = BearerVerifier(self.registry.path)
        self.assertEqual(restarted.execution_principal(renewed["access_token"]), self.root)
        self.assertEqual(restarted.federated_principal(renewed["access_token"], scope="read"), self.root)
        self.assertEqual(restarted.bridge_read_principal(renewed["access_token"]), self.root)
        self.assertEqual(restarted.bridge_read_principal(self.old_read),
                         self.old_read.split("_", 2)[1])
        with self.assertRaises(PermissionError):
            restarted.bridge_read_principal(result["access_token"])
        self.assertFalse(restarted.verify(second, required_scope="gway:feed-publish"))
        with self.assertRaises(ValueError):
            self.connect(renewed["access_token"])
