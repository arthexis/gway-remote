"""One-time bearer-link browser flow for a pre-registered OAuth client.

Do not deploy as a public service before the OAuth transport and client
acceptance tests are completed. This component never exposes token issuance
through MCP or Agent Ops.
"""
import base64
import hashlib
from html import escape
import hmac
import re
import secrets
import time
import threading
from functools import wraps
from urllib.parse import urlencode, urlsplit

from .mcp_bearer import BearerRegistry, COMBINED_SCOPE

MAX_PENDING = 1024

RESOURCE = "https://remote.arthexis.com/mcp"
ISSUER = "https://remote.arthexis.com"
ANDROID_CLIENT = "gway-remote-android"
ANDROID_REDIRECT = ISSUER + "/oauth/android/callback"
ANDROID_CONNECT = "/connect/android"


def _challenge(verifier):
    if not isinstance(verifier, str) or not 43 <= len(verifier) <= 128:
        return None
    if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~" for c in verifier):
        return None
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def _safe_redirect(value, redirect):
    parsed = urlsplit(value)
    allowed = urlsplit(redirect)
    return bool(value == redirect and parsed.scheme == "https"
                and parsed.netloc == allowed.netloc and not parsed.fragment)


def _callback_origin(redirect):
    """Build a CSP source from protected configuration, never request input."""
    try:
        if not isinstance(redirect, str) or any(ord(char) <= 32 or ord(char) == 127 for char in redirect):
            raise ValueError()
        parsed = urlsplit(redirect)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.fragment
                or parsed.username is not None or parsed.password is not None
                or parsed.netloc.endswith(":")
                or not re.fullmatch(r"[A-Za-z0-9.\[\]:-]+", parsed.netloc)
                or (parsed.port is not None and parsed.port < 1)):
            raise ValueError()
    except ValueError:
        raise ValueError("pre_registered_https_redirect_required") from None
    return "https://" + parsed.netloc


OAUTH_PAGE_STYLE = ("<style>body{font:1rem system-ui;background:#111827;color:#f9fafb;"
            "padding:3rem 1rem}main{max-width:30rem;margin:auto}"
            "input{box-sizing:border-box;width:100%;padding:.85rem;margin:.8rem 0;"
            "font-size:1rem;border-radius:.5rem}button{padding:.85rem 1.4rem;"
            "border:0;border-radius:.5rem;cursor:pointer}</style>")


def _html(form_token, *, requested_scope="gway:read", selectable=False, connect_path="/connect",
          unified=False):
    """Show the requested scope. Only missing client scope permits user selection."""
    if connect_path not in ("/connect", ANDROID_CONNECT):
        raise ValueError("invalid_connect_path")
    scope_text = escape(requested_scope, quote=True)
    scope_choice = (
        "<p>Connect with your operator bearer. This authorizes ordinary GWay Remote operations.</p>"
        if unified else
        "<p>Client requested: <strong>" + scope_text + "</strong>.</p>"
        "<fieldset><legend>Authorize this connection</legend>"
        "<label><input type='radio' name='scope' value='gway:read' checked>"
        " Read-only (read bearer)</label>"
        "<label><input type='radio' name='scope' value='gway:execute'>"
        " Read and execute commands (execute bearer; explicitly grants broader access)"
        "</label></fieldset>"
        if selectable else
        "<p>Requested permission: <strong>" + scope_text + "</strong></p>"
    )
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Connect GWA Remote</title>"
            + OAUTH_PAGE_STYLE
            + "<style>input[type=radio]{width:auto;margin:.6rem .4rem;padding:0}fieldset label{display:block}</style></head><body>"
            "<main><h1>Connect GWA Remote</h1><p>Enter a GWay Remote bearer "
            "issued on Watchtower for the permission shown below. The proof is "
            "not stored in the browser session.</p>"
            + "<form method='post' action='" + connect_path + "'>"
            + scope_choice
            + "<input type='hidden' name='csrf' value='" + escape(form_token, quote=True) + "'>"
            "<label for='bearer'>GWay Remote bearer token</label>"
            "<input id='bearer' name='bearer' type='password' autocomplete='off' "
            "autocapitalize='off' spellcheck='false' required>"
            "<button type='submit'>Connect</button></form></main></body></html>")


def _connect_error(scope):
    """Helpful but non-oracular error: never disclose whether a proof exists."""
    requested = escape(scope, quote=True)
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>GWA Remote connection denied</title>" + OAUTH_PAGE_STYLE
            + "</head><body><main><h1>Connection not authorized</h1>"
            "<p>The requested permission was <strong>" + requested + "</strong>. "
            "Use a valid Watchtower bearer for the connection. After operator migration, "
            "use an operator bearer issued by the trusted administrator; legacy tokens "
            "do not gain privileges.</p>"
            "<p>Start a new connection from ChatGPT; this form cannot be reused. "
            "No token information is displayed.</p></main></body></html>")


def _serialized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


class LinkFlow:
    """Ephemeral browser state; no token retained in session state."""
    def __init__(self, registry, *, client_id, redirect_uri, resource=RESOURCE):
        from .mcp_bearer import PROBE_CLIENT
        if not client_id or client_id == PROBE_CLIENT or not _safe_redirect(redirect_uri, redirect_uri):
            raise ValueError("pre_registered_https_redirect_required")
        if resource != RESOURCE:
            raise ValueError("unexpected_resource")
        self.callback_origin = _callback_origin(redirect_uri)
        self.registry = registry
        self.client_id = client_id
        if client_id == ANDROID_CLIENT and redirect_uri != ANDROID_REDIRECT:
            raise ValueError("android_redirect_mismatch")
        self.connect_path = ANDROID_CONNECT if client_id == ANDROID_CLIENT else "/connect"
        self.redirect_uri = redirect_uri
        self.resource = resource
        self._lock = threading.RLock()
        self.pending = {}
        self.codes = {}

    def _purge(self):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[3] > now}
        self.codes = {k: v for k, v in self.codes.items() if v[1] > now}

    @_serialized
    def begin(self, *, client_id, redirect_uri, resource, response_type,
              code_challenge, code_challenge_method, state, scope=None):
        if client_id != self.client_id or not _safe_redirect(redirect_uri, self.redirect_uri):
            raise ValueError("invalid_client")
        if resource != self.resource or response_type != "code" or code_challenge_method != "S256":
            raise ValueError("invalid_request")
        combined_request = scope in ("gway:read gway:execute", "gway:execute gway:read")
        if scope not in (None, "gway:read", "gway:execute") and not combined_request:
            raise ValueError("invalid_scope")
        if not isinstance(code_challenge, str) or len(code_challenge) != 43:
            raise ValueError("invalid_pkce")
        if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in code_challenge):
            raise ValueError("invalid_pkce")
        if not isinstance(state, str) or not 8 <= len(state) <= 2048:
            raise ValueError("invalid_state")
        self._purge()
        if len(self.pending) + len(self.codes) >= MAX_PENDING:
            raise ValueError("link_capacity_reached")
        session = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        # Explicit operator consent can grant a broader scope than a read-only
        # client requested (RFC 6749 section 3.3). The token response carries
        # the actual scope; no implicit escalation is permitted.
        unified = self.registry.operator_identity() is not None
        selectable = not unified and (scope in (None, "gway:read") or combined_request)
        requested_scope = COMBINED_SCOPE if unified else ("gway:read" if combined_request else scope or "gway:read")
        self.pending[session] = (csrf, code_challenge, state, time.monotonic() + 300,
                                 requested_scope, selectable)
        return session, _html(csrf, requested_scope=scope or "gway:read", selectable=selectable,
                              connect_path=self.connect_path, unified=unified)

    @_serialized
    def connect(self, session, csrf, bearer, *, selected_scope=None):
        pending = self.pending.pop(session, None)
        if pending is None:
            raise ValueError("session_unavailable")
        if time.monotonic() > pending[3]:
            raise ValueError("expired_session")
        if not isinstance(csrf, str) or not hmac.compare_digest(csrf, pending[0]):
            raise ValueError("csrf_denied")
        unified = self.registry.operator_identity() is not None
        if unified != (pending[4] == COMBINED_SCOPE):
            # A consent page rendered before enrollment is not the new operator
            # consent. Discard it rather than reinterpreting a legacy proof.
            raise ValueError("session_unavailable")
        scope = pending[4]
        if selected_scope is not None:
            if not pending[5] or selected_scope not in ("gway:read", "gway:execute"):
                raise ValueError("scope_selection_denied")
            scope = selected_scope
        if scope == COMBINED_SCOPE:
            if not self.registry.is_operator_parent(bearer):
                raise ValueError("invalid_bearer")
        elif not self.registry.verify(bearer, required_scope=scope):
            raise ValueError("invalid_bearer")
        # The UI explicitly labels execute as "Read and execute". A combined
        # parent may grant BOTH on that selection; old execute-only parents
        # retain their former execute-only semantics. Never exceed the parent.
        if (scope == "gway:execute" and
                self.registry.verify(bearer, required_scope="gway:read")):
            scope = COMBINED_SCOPE
        code = secrets.token_urlsafe(40)
        self.codes[hashlib.sha256(code.encode()).digest()] = (
            pending[1], time.monotonic() + 60, bearer.split("_", 2)[1], scope, unified)
        return self.redirect_uri + ("&" if "?" in self.redirect_uri else "?") + urlencode(
            {"code": code, "state": pending[2], "iss": ISSUER})


    def authorization_error_redirect(self, *, client_id, redirect_uri, state, error="invalid_request"):
        """RFC 9207: return issuer on safe, client-bound OAuth error redirects.

        Never redirect to a caller-supplied callback unless it exactly matches
        the pre-registered client. Invalid clients stay local HTTP 400.
        """
        if (client_id != self.client_id or
                not isinstance(redirect_uri, str) or
                not _safe_redirect(redirect_uri, self.redirect_uri) or
                not isinstance(state, str) or not 8 <= len(state) <= 2048):
            return None
        if error not in ("invalid_request", "invalid_scope", "unsupported_response_type"):
            error = "invalid_request"
        return self.redirect_uri + ("&" if "?" in self.redirect_uri else "?") + urlencode(
            {"error": error, "state": state, "iss": ISSUER})

    @_serialized
    def redeem(self, *, client_id, code, redirect_uri, code_verifier, grant_type, resource):
        if client_id != self.client_id or redirect_uri != self.redirect_uri or resource != self.resource or grant_type != "authorization_code":
            raise ValueError("invalid_grant")
        if not isinstance(code, str):
            raise ValueError("invalid_grant")
        stored = self.codes.pop(hashlib.sha256(code.encode()).digest(), None)
        if stored is None or time.monotonic() > stored[1] or not hmac.compare_digest(stored[0], _challenge(code_verifier) or ""):
            raise ValueError("invalid_grant")
        if stored[4] != (self.registry.operator_identity() is not None):
            raise ValueError("invalid_grant")
        # The requested scope must match the pre-issued operator credential.
        # The derived credential cannot outlive or exceed its parent.
        return self.registry.issue_oauth_pair(
            parent_id=stored[2], scope=stored[3], client_id=client_id,
            expected_operator_mode=stored[4])

    @_serialized
    def refresh(self, *, client_id, refresh_token, grant_type, resource=None):
        from .mcp_bearer import PROBE_CLIENT
        if (client_id not in (self.client_id, PROBE_CLIENT) or resource not in (None, self.resource)
                or grant_type != "refresh_token"):
            raise ValueError("invalid_grant")
        return self.registry.rotate_oauth_refresh(
            token=refresh_token, client_id=client_id)
