"""Watchtower federation coordinator; never opens or executes local providers.

The caller supplies a transport that is already bound to attested node IDs.
"""
from .mcp_federated_catalog import catalog_from_nodes, route_provider_call, FederationError
import re
from concurrent.futures import Future, ThreadPoolExecutor
import subprocess
import logging
import threading
import time

_LOG = logging.getLogger(__name__)
TRANSPORT_ERRORS = (OSError, subprocess.SubprocessError)


def failure_category(exc):
    if isinstance(exc, PermissionError):
        return 'permission_denied'
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return 'timeout'
    if isinstance(exc, subprocess.CalledProcessError):
        return 'ssh_exit'
    if isinstance(exc, OSError):
        return 'transport_error'
    return 'invalid_catalog'


def discover_node(transport, node, selection=None, requested_tool=None):
    """At most two read-only attempts; never retry authorization or invalid data."""
    started = time.monotonic()
    supports = getattr(transport, 'supports_discovery', None)
    if callable(supports) and supports(node) is False:
        return None, {'state': 'excluded', 'category': 'policy_excluded', 'attempts': 0, 'elapsed_ms': 0}
    # A receiver rollback may reject the new verb. Spend at most the existing
    # two-attempt budget, including a compatibility fallback, never two more.
    fallback = False
    for attempt in (1, 2):
        try:
            request = {'operation': 'provider_list'} if selection is None else {
                'operation': 'provider_select', 'providers': list(selection)}
            if requested_tool is not None:
                from .mcp_provider_selection import validate_tool_hint
                request = {'operation': 'provider_select_tool', 'providers': list(selection),
                           'tool': validate_tool_hint(list(selection), requested_tool)}
            response = transport.invoke(node, request, trusted_scope='read')
            if selection is not None and any(p['provider'] not in selection
                                             for p in response['providers']):
                raise FederationError("unexpected_selected_provider")
            # Authenticate and validate the entire reply before counting it.
            _, routes = catalog_from_nodes((), {node: response})
        except PermissionError:
            _LOG.warning('mcp_federation node=%s stage=provider_list category=permission_denied elapsed_ms=%d',
                         node, int((time.monotonic()-started)*1000))
            return None, {'state': 'denied', 'category': 'permission_denied', 'attempts': attempt,
                          'elapsed_ms': int((time.monotonic()-started)*1000)}
        except TRANSPORT_ERRORS as exc:
            category = failure_category(exc)
            _LOG.warning('mcp_federation node=%s stage=provider_list attempt=%d category=%s elapsed_ms=%d',
                         node, attempt, category, int((time.monotonic()-started)*1000))
            if attempt == 1 and selection is not None and category == 'ssh_exit':
                selection, requested_tool = None, None
                fallback = True
            if attempt == 2:
                return None, {'state': 'unavailable', 'category': category, 'attempts': attempt,
                              'elapsed_ms': int((time.monotonic()-started)*1000)}
        else:
            status = {'state': 'available', 'category': 'ok', 'attempts': attempt,
                      'elapsed_ms': int((time.monotonic()-started)*1000),
                      'provider_count': sum(p['status'] == 'available' for p in response['providers']),
                      'declared_provider_count': len(response['providers']), 'tool_count': len(routes)}
            timings = [{ 'provider': p['provider'], 'state': p['status'], 'elapsed_ms': p['discovery_ms']}
                       for p in response['providers']
                       if type(p.get('discovery_ms')) is int and 0 <= p['discovery_ms'] <= 120000]
            if timings:
                status['provider_timings'] = timings
                # Only subtract a consistent, bounded full batch from a single
                # successful attempt. The remainder includes transport and setup.
                batch = response['providers'][0].get('discovery_batch_ms')
                if (attempt == 1 and type(batch) is int
                        and len(timings) == len(response['providers'])
                        and max(t['elapsed_ms'] for t in timings) <= batch <= min(status['elapsed_ms'], 120000)
                        and all(type(p.get('discovery_batch_ms')) is int
                                and p['discovery_batch_ms'] == batch for p in response['providers'])):
                    status['provider_batch_ms'] = batch
                    status['outside_provider_batch_ms'] = status['elapsed_ms'] - batch
            if selection is not None:
                status['selected'] = True
            if fallback:
                status['selection_fallback'] = True
            if attempt == 2:
                _LOG.info('mcp_federation node=%s stage=provider_list category=recovered elapsed_ms=%d', node, status['elapsed_ms'])
            return response, status


def transient_provider_outage(entry):
    error = entry.get("error")
    return (entry["status"] == "unavailable" and entry["tools"] == []
            and type(error) is dict and error.get("provider") == entry["provider"]
            and error.get("code") in ("provider_unavailable", "provider_timeout"))


class DiscoveryRoutes(dict):
    """Live routes only; past names are used solely for 503 classification."""
    def __init__(self, routes, health, prior, *, canonical=False, abb_drive_unavailable=False,
                 provider_outages=None):
        super().__init__(routes)
        self.health = health
        self.prior = prior
        self.canonical = canonical
        self.abb_drive_unavailable = abb_drive_unavailable
        self.provider_outages = provider_outages or {}

    def unavailable_scope(self, name, arguments):
        from .node_exec_contract import RELAY_ONLY_NODE
        # An attested provider outage can classify only recently observed
        # tools, never infer unknown routes or authorize stale dispatch.
        if (self.canonical and self.abb_drive_unavailable
                and arguments.get("node") == RELAY_ONLY_NODE
                and name.startswith("arthexis__")):
            return self.prior.get(RELAY_ONLY_NODE, {}).get(name)
        node = arguments.get('node', 'gway-001')
        if type(node) is not str:
            return None
        if name not in self and name in self.provider_outages.get(node, ()):
            return 'read'
        if 'node' not in arguments and name not in self.prior.get(node, {}):
            matches = [n for n, names in self.prior.items()
                       if name in names and name.startswith(n.replace('-', '_') + '_')]
            if len(matches) == 1:
                node = matches[0]
        scope = self.prior.get(node, {}).get(name)
        if (scope == 'execute' and self.canonical and 'node' not in arguments
                and not name.startswith(node.replace('-', '_') + '_')):
            return None
        if self.health.get(node, {}).get('state') == 'unavailable':
            return scope
        return None

    def temporarily_unavailable(self, name, arguments, *, has_exec=False):
        scope = self.unavailable_scope(name, arguments)
        return scope == 'read' or (scope == 'execute' and has_exec)


class FederatedProviders:
    def __init__(self, *, transport, nodes, canonical=False, legacy_aliases=True):
        if not callable(nodes) or not callable(getattr(transport, "invoke", None)):
            raise TypeError("trusted transport and node inventory required")
        self.transport = transport
        self.nodes = nodes
        self.canonical = canonical
        self.legacy_aliases = legacy_aliases
        self.agentops_status_channel = None
        self._prior = {}
        self._prior_provider_reads = {}
        self._prior_lock = threading.Lock()

        self._discovery_lock = threading.Lock()
        self._inflight = {}
        # Transport capability hint only: never a catalog or permission cache.
        self._select_support = {}
        self._select_tool_support = {}

    def _discover_shared(self, node, selection=None, requested_tool=None):
        """Coalesce overlapping live probes only; never cache a completed route.

        Every caller still passes public scope admission and the node's fresh
        declaration check. A denied or malformed catalog is never retried here.
        """
        key = ((node, selection, requested_tool) if requested_tool is not None else
               (node, selection) if selection is not None else node)
        with self._discovery_lock:
            future = self._inflight.get(key)
            leader = future is None
            if leader:
                future = Future()
                self._inflight[key] = future
        if leader:
            try:
                result = (discover_node(self.transport, node, selection, requested_tool)
                          if requested_tool is not None else
                          discover_node(self.transport, node) if selection is None
                          else discover_node(self.transport, node, selection))
            except BaseException as exc:
                with self._discovery_lock:
                    self._inflight.pop(key, None)
                    future.set_exception(exc)
                raise
            else:
                with self._discovery_lock:
                    self._inflight.pop(key, None)
                    future.set_result(result)
                return result
        # Two 15-second pinned SSH attempts plus a small scheduling margin.
        # No stale declarations are admitted on timeout.
        try:
            return future.result(timeout=35)
        except TimeoutError:
            return None, {"state": "unavailable", "category": "timeout",
                          "attempts": 0, "elapsed_ms": 35000}

    def discover(self, builtins=()):
        return self._discover(builtins=builtins)

    def discover_catalog(self, builtins=()):
        """List healthy contracts without using the result to dispatch calls."""
        return self._discover(builtins=builtins, catalog_only=True)

    def discover_for_call(self, name, *, node=None):
        """Read fresh declarations from the explicit target, or discover across the fleet."""
        from .mcp_provider_selection import source_candidates
        enrolled = tuple(self.nodes())
        if node is not None and (type(node) is not str or node not in enrolled):
            raise FederationError("unknown_node")
        nodes = enrolled if node is None else (node,)
        selection = source_candidates(name, enrolled)
        hint = name.split("__", 1)[1] if selection == ("odoo",) else None
        return self._discover(nodes=nodes, enrolled=enrolled, selection=selection,
                              requested_tool=hint)

    def _discover(self, builtins=(), *, nodes=None, enrolled=None,
                  selection=None, requested_tool=None, catalog_only=False):
        replies, health = {}, {}
        nodes = tuple(self.nodes()) if nodes is None else nodes
        enrolled = nodes if enrolled is None else enrolled
        now = time.monotonic()
        with self._prior_lock:
            supported = {n for n, seen in self._select_support.items()
                         if n in nodes and 0 <= now - seen <= 300}
            tool_supported = {n for n, seen in self._select_tool_support.items()
                              if n in nodes and 0 <= now - seen <= 300}
        def discover_one(node):
            from .node_exec_contract import RELAY_ONLY_NODE
            if node == RELAY_ONLY_NODE and not self.canonical:
                # A new ABB instance must never acquire a legacy name.
                return None, {'state': 'excluded', 'category': 'policy_excluded',
                              'attempts': 0, 'elapsed_ms': 0}
            try:
                if selection is not None and node in supported:
                    if requested_tool is not None and node in tool_supported:
                        response, status = self._discover_shared(node, selection, requested_tool)
                    else:
                        response, status = self._discover_shared(node, selection)
                    # discover_node owns the total two-attempt budget.
                    return response, status
                return self._discover_shared(node)
            except (PermissionError, ValueError, TypeError, KeyError) as exc:
                _LOG.warning('mcp_federation node=%s stage=provider_list category=%s',
                             node, failure_category(exc))
                raise
        if len(nodes) <= 1:
            results = [discover_one(node) for node in nodes]
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(nodes))) as pool:
                results = list(pool.map(discover_one, nodes))
        for node, (response, status) in zip(nodes, results):
            health[node] = status
            if response is not None:
                replies[node] = response
        tools, routes = catalog_from_nodes(builtins, replies)
        conflicts = {} if catalog_only else None
        if self.canonical:
            from .mcp_node_routing import canonical_catalog
            tools, routes = canonical_catalog(builtins, tools, routes,
                                              legacy_aliases=self.legacy_aliases,
                                              catalog_conflicts=conflicts)
            if conflicts:
                # Identifiers are validated by catalog_from_nodes. Bound the
                # log to one summary and never emit contract contents.
                from itertools import islice
                _LOG.warning("mcp_federation withheld_count=%d conflicts=%s", len(conflicts),
                             [(c.tool, c.nodes, c.fields) for c in islice(conflicts.values(), 4)])
        # The replies have passed catalog_from_nodes validation. Only a
        # positively attested, empty and policy-allowed ABB outage entry qualifies.
        from .node_exec_contract import (RELAY_ONLY_NODE, ABB_ARTHEXIS_TRANSIENT_ERRORS,
                                         abb_provider_catalog_allowed)
        abb_drive_unavailable = any(
            p["provider"] == "arthexis" and p["status"] == "unavailable"
            and abb_provider_catalog_allowed(p)
            and type(p.get("error")) is dict
            and p["error"].get("provider") == "arthexis"
            and type(p["error"].get("code")) is str
            and p["error"]["code"] in ABB_ARTHEXIS_TRANSIENT_ERRORS
            for p in replies.get(RELAY_ONLY_NODE, {}).get("providers", ()))
        provider_outages = {}
        observed_reads = {}
        if self.canonical and not conflicts:
            for name, route in routes.items():
                for node, actual in route[5].items():
                    if node != RELAY_ONLY_NODE and actual[3:5] == ("read", True):
                        observed_reads.setdefault(node, {})[name] = actual[1]

        # Only validated current declarations can update historical names.
        # Bounded by enrolled nodes and catalog limits; never used to dispatch.
        now = time.monotonic()
        with self._prior_lock:
            self._select_support = {n: stamp for n, stamp in self._select_support.items()
                                    if n in enrolled and now - stamp <= 300}
            self._select_tool_support = {n: stamp for n, stamp in self._select_tool_support.items()
                                         if n in enrolled and now - stamp <= 300}
            for node, response in replies.items():
                providers = response["providers"]
                if selection is None or "odoo" in selection:
                    if any(p["provider"] == "odoo" and p.get("supports_provider_select_tool") is True
                           for p in providers):
                        self._select_tool_support[node] = now
                    else:
                        self._select_tool_support.pop(node, None)
                if (health[node].get("selected") is True or
                        (providers and all(p.get("supports_provider_select") is True for p in providers))):
                    self._select_support[node] = now
                else:
                    self._select_support.pop(node, None)
            self._prior = {n: entry for n, entry in self._prior.items()
                           if n in enrolled and now-entry[0] <= 300}
            for node in replies if selection is None and not conflicts else ():
                if node == RELAY_ONLY_NODE and abb_drive_unavailable:
                    # Retain only the bounded pre-outage observation, without
                    # extending its TTL or putting it back into the live routes.
                    continue
                names = {name: route[3] for name, route in routes.items()
                         if node in (route[5] if len(route) > 5 else (route[0],))}
                self._prior[node] = (now, names)
            # A successful node probe can carry a transient provider error.
            # Keep the earlier read observation through that error at its
            # original timestamp. A missing, denied or changed declaration
            # clears the observed names for that provider.
            self._prior_provider_reads = {
                n: {name: item for name, item in known.items() if 0 <= now - item[1] <= 300}
                for n, known in self._prior_provider_reads.items() if n in enrolled
            }
            if self.canonical and not conflicts:
                for node, response in replies.items():
                    if node == RELAY_ONLY_NODE:
                        continue  # Keep the separately reviewed ABB policy.
                    providers = response["providers"]
                    transient = {p["provider"] for p in providers if transient_provider_outage(p)}
                    # Targeted tools/list hints cannot prove that other tools
                    # disappeared. Only complete provider catalogs can do so.
                    if requested_tool is not None:
                        continue
                    known = self._prior_provider_reads.setdefault(node, {})
                    for name, (source, _) in tuple(known.items()):
                        if source in transient:
                            provider_outages.setdefault(node, set()).add(name)
                        elif not health[node].get("selected") or source in selection:
                            del known[name]
                    known.update({name: (source, now)
                                  for name, source in observed_reads.get(node, {}).items()})
            prior = {n: entry[1] for n, entry in self._prior.items()}
        snapshot = DiscoveryRoutes(routes, health, prior, canonical=self.canonical,
                                   abb_drive_unavailable=abb_drive_unavailable,
                                   provider_outages=provider_outages)
        if catalog_only:
            # Diagnostic metadata only. Never persist it in prior routes or
            # consult it for dispatch. The status projection joins visible routes.
            snapshot.registration_revisions = {
                (node, p["provider"]): p["revision"]
                for node, reply in replies.items() for p in reply["providers"]
                if p["status"] == "available" and re.fullmatch(r"[0-9a-f]{40}", p["revision"])
            }
            snapshot.withheld_conflicts = len(conflicts)
        return tools, snapshot

    def can_direct_agentops_status(self, name, arguments):
        """Only the fixed, explicitly addressed status read skips remote discovery."""
        from .mcp_principal_admission import owner_bound
        return (self.canonical and name == "agentops__status"
                and arguments == {"node": "gway-001"} and not owner_bound("agentops"))

    def direct_agentops_status(self):
        # The existing pinned transport still checks enrollment and peer identity.
        # The read verb makes the receiver check the registered provider and fresh
        # live declaration in the same stdio session. Unsupported or changed
        # declarations fail closed; never retry via provider_call or another node.
        node = "gway-001"
        if not self.canonical or node not in self.nodes():
            raise FederationError("unknown_node")
        from .mcp_principal_admission import owner_bound
        if owner_bound("agentops"):
            raise PermissionError("principal_bound_transport_required")
        if self.agentops_status_channel is not None:
            from .agentops_status_channel import NotDispatched
            try:
                return self.agentops_status_channel.call()
            except NotDispatched:
                pass  # No work was handed to 001; the pinned SSH path is safe.
        return self.transport.invoke(
            node, {"operation": "provider_read", "provider": "agentops",
                   "tool": "status", "arguments": {}}, trusted_scope="read")

    def can_direct_android_status(self, name, arguments):
        """Only the canonical, explicitly addressed Android observation on 001."""
        from .mcp_principal_admission import owner_bound
        return (self.canonical and name == "android__status"
                and arguments == {"node": "gway-001"} and not owner_bound("android"))

    def direct_android_status(self):
        node = "gway-001"
        if not self.canonical or node not in self.nodes():
            raise FederationError("unknown_node")
        from .mcp_principal_admission import owner_bound
        if owner_bound("android"):
            raise PermissionError("principal_bound_transport_required")
        # Always use the read verb, even if the client has execute scope. 001
        # validates its installed provider and current read declaration in the
        # same session as #916; no catalog cache, alternate node or write fallback.
        from .mcp_https_read_contract import ANDROID, read_request
        return self._extended_https_or_ssh(ANDROID, read_request(ANDROID, {}))

    def _extended_https_or_ssh(self, operation, request):
        channel = self.agentops_status_channel
        if channel is not None and getattr(channel, "extended_reads", False) is True:
            from .agentops_status_channel import NotDispatched
            try:
                return channel.call(operation, request["arguments"])
            except NotDispatched:
                from .mcp_https_read_contract import ASSIGNMENTS, REPO_READS
                from .mcp_perf_profile import no_https_worker
                configured = getattr(channel, "repo_reads", ())
                if ((operation in REPO_READS and isinstance(configured, (set, frozenset))
                     and operation in configured)
                    or (operation == ASSIGNMENTS and getattr(channel, "page_reads", False) is True)
                    or (operation not in REPO_READS and operation != ASSIGNMENTS)):
                    no_https_worker()  # Count misses only for enabled HTTPS routes.
        return self.transport.invoke("gway-001", request, trusted_scope="read")

    def bounded_read_provider(self, name, arguments):
        """Exact direct-read allowlist; the receiver still authorizes the tool."""
        from .mcp_principal_admission import owner_bound

        if not self.canonical or type(arguments) is not dict or arguments.get("node") != "gway-001":
            return None
        keys = set(arguments) - {"node"}

        def integer(key, low, high, default=None):
            value = arguments.get(key, default)
            return type(value) is int and low <= value <= high

        if name == "android__release_status" and not keys:
            return None if owner_bound("android") else "android"
        if name == "agentops__issues" and not keys:
            return None if owner_bound("agentops") else "agentops"
        if name == "agentops__assignment_candidates":
            cursor = arguments.get("cursor")
            if (keys <= {"limit", "cursor"} and integer("limit", 1, 50, 25)
                    and ("cursor" not in keys or (type(cursor) is str
                         and re.fullmatch(r"[A-Za-z0-9_-]{1,768}", cursor)))):
                return None if owner_bound("agentops") else "agentops"
        def matching(key, pattern):
            value = arguments.get(key)
            return type(value) is str and re.fullmatch(pattern, value) is not None

        if name in {"repo__github_workflow_status", "repo__github_commit_checks",
                    "repo__github_workflow_runs", "repo__github_branch_effective_rules", "repo__context"}:
            repository = arguments.get("repository")
            if not (type(repository) is str and len(repository) <= 200
                    and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)):
                return None
            if name == "repo__github_workflow_status":
                valid = keys == {"repository", "run_id"} and integer("run_id", 1, 10**18)
            elif name == "repo__github_commit_checks":
                valid = keys == {"repository", "sha"} and matching("sha", r"[0-9a-f]{40}")
            elif name == "repo__context":
                valid = ({"repository", "number"} <= keys <= {"repository", "number", "include_workflow_jobs"}
                         and integer("number", 1, 2**31 - 1)
                         and ("include_workflow_jobs" not in keys
                              or type(arguments["include_workflow_jobs"]) is bool))
            elif name == "repo__github_branch_effective_rules":
                branch = arguments.get("branch")
                valid = (keys == {"repository", "branch"} and matching("branch", r"[A-Za-z0-9_./-]{1,200}")
                         and ".." not in branch and not branch.startswith(("/", ".")))
            else:
                valid = (keys <= {"repository", "branch", "event", "status", "limit", "page", "workflow_id"}
                         and integer("limit", 1, 20, 10) and integer("page", 1, 50, 1)
                         and ("workflow_id" not in keys or integer("workflow_id", 1, 10**18))
                         and all(key not in keys or matching(key, r"[A-Za-z0-9_./-]{1,100}")
                                 for key in ("branch", "event"))
                         and ("status" not in keys or matching("status",
                              r"queued|in_progress|completed|success|failure|cancelled|timed_out|neutral")))
            if valid:
                return None if owner_bound("repo") else "repo"
        elif name == "odoo__crm_stage_list":
            if (keys <= {"limit", "offset"} and integer("limit", 1, 50, 20)
                    and integer("offset", 0, 200, 0)):
                return None if owner_bound("odoo") else "odoo"
        elif name == "odoo__crm_opportunity_search":
            query = arguments.get("query")
            if (keys <= {"limit", "offset", "partner_id", "stage_id", "team_id", "query", "porsche_ticket"}
                    and integer("limit", 1, 50, 20) and integer("offset", 0, 200, 0)
                    and all(key not in keys or integer(key, 1, 2**31 - 1)
                            for key in ("partner_id", "stage_id", "team_id"))
                    and ("query" not in keys or (type(query) is str and 1 <= len(query) <= 120
                         and query.strip() and not any(ord(char) < 32 for char in query)))
                    and ("porsche_ticket" not in keys or matching("porsche_ticket", r"[0-9]{1,12}"))):
                return None if owner_bound("odoo") else "odoo"
        elif name == "odoo__quotation_search":
            query = arguments.get("query")
            if (keys in ({"query"}, {"query", "limit"}) and type(query) is str
                    and 1 <= len(query) <= 120 and query.strip()
                    and not any(ord(c) < 32 for c in query) and integer("limit", 1, 50, 20)):
                return None if owner_bound("odoo") else "odoo"
        return None

    def direct_bounded_read(self, name, arguments):
        provider = self.bounded_read_provider(name, arguments)
        node = "gway-001"
        if provider is None or node not in self.nodes():
            raise FederationError("invalid_direct_read")
        # Reuse the pinned read transport. 001 freshly classifies the exact
        # installed declaration, then validates the unmodified provider args.
        # No cache, fallback, extra discovery or write retry after dispatch.
        request = {"operation": "provider_read", "provider": provider,
                   "tool": name.split("__", 1)[1],
                   "arguments": {key: val for key, val in arguments.items() if key != "node"}}
        from .mcp_https_read_contract import DIRECT_OPERATIONS, read_request
        operation = DIRECT_OPERATIONS.get(name)
        if operation is not None:
            try:
                read_request(operation, request["arguments"])
            except ValueError:
                pass  # Preserve the existing SSH admission contract.
            else:
                return self._extended_https_or_ssh(operation, request)
        return self.transport.invoke(node, request, trusted_scope="read")

    def exact_task_status_read(self, name, arguments, routes):
        """Is this admitted discovery snapshot eligible for the opt-in read path?"""
        from .mcp_https_read_contract import TASK_STATUS
        return name == "agentops__task_status" and self._exact_https_read(
            name, arguments, routes, "task_status", TASK_STATUS, "task_reads")

    def _exact_https_read(self, name, arguments, routes, tool, operation, flag, *, provider="agentops"):
        channel = self.agentops_status_channel
        if provider == "repo" or flag == "ledger_pages":
            configured = getattr(channel, flag, ())
            enabled = isinstance(configured, (set, frozenset)) and operation in configured
        else:
            enabled = getattr(channel, flag, False) is True
        if (not self.canonical or not enabled or type(arguments) is not dict
                or arguments.get("node") != "gway-001" or name not in routes):
            return False
        from .mcp_node_routing import selected_route
        from .mcp_https_read_contract import read_request
        try:
            route, downstream = selected_route(routes[name], name, arguments)
            if (route[:4] != ("gway-001", provider, tool, "read")
                    or len(route) < 5 or route[4] is not True):
                return False
            read_request(operation, downstream)
        except (FederationError, PermissionError, ValueError):
            return False
        return True

    def call(self, name, arguments, *, authorized_scope, routes=None, verified_principal=None, financial_receipt_reader=None, observation_read_principal=None):
        """Dispatch a route already authenticated and classified by the gateway.

        The HTTP gateway may pass the exact routes snapshot used for public OAuth
        admission. Standalone internal callers retain discovery by default.
        The node still validates the live registered tool and read guard.
        """
        if routes is None:
            _, routes = self.discover()
        from .arthexis_observation_relay import TOOL as observation_tool, refresh
        if name in routes and routes[name][1:3] == ("arthexis", observation_tool):
            if authorized_scope != "execute":
                raise PermissionError("observation_refresh_denied")
            return refresh(self, name, arguments, routes, verified_principal, observation_read_principal)
        from .financial_receipt import TOOL as financial_tool
        if name in routes and routes[name][1:3] == ("arthexis", financial_tool):
            from .mcp_node_routing import selected_route
            route, downstream = selected_route(routes[name], name, arguments)
            if (route[:4] != ("ocpp-abb-1", "arthexis", financial_tool, "execute")
                    or authorized_scope != "execute" or not callable(financial_receipt_reader)
                    or set(downstream) != {"source_request_id"}):
                raise PermissionError("financial_receipt_admission_denied")
            document = financial_receipt_reader(downstream["source_request_id"])
            arguments = {**arguments, "document_json": document}
        invoke = self.transport.invoke
        channel = self.agentops_status_channel
        from .mcp_https_read_contract import (RECURRING_GET, REPO_CONTEXT_CHECKS, SCHEDULED_GET,
                                             TASK_LIST, TASK_STATUS, WORKSPACE_STATUS,
                                             RECURRING_LIST, SCHEDULED_LIST,
                                             DAILY_HEALTH_STATUS, WORKFLOW_LIST, REPO_PR,
                                             REPO_ISSUE, WORKFLOW_HEALTH, REVIEW_SUMMARY, OBSERVE_SUMMARY)
        read_operation = read_tool = None
        read_provider = "agentops"
        if self.exact_task_status_read(name, arguments, routes):
            read_operation, read_tool = TASK_STATUS, "task_status"
        elif name == "agentops__scheduled_get" and self._exact_https_read(
                name, arguments, routes, "scheduled_get", SCHEDULED_GET, "scheduled_get"):
            read_operation, read_tool = SCHEDULED_GET, "scheduled_get"
        elif name == "agentops__recurring_get" and self._exact_https_read(
                name, arguments, routes, "recurring_get", RECURRING_GET, "recurring_get"):
            read_operation, read_tool = RECURRING_GET, "recurring_get"
        elif name == "agentops__task_list" and self._exact_https_read(
                name, arguments, routes, "task_list", TASK_LIST, "task_list"):
            read_operation, read_tool = TASK_LIST, "task_list"
        elif name == "agentops__scheduled_list" and self._exact_https_read(
                name, arguments, routes, "scheduled_list", SCHEDULED_LIST, "ledger_pages"):
            read_operation, read_tool = SCHEDULED_LIST, "scheduled_list"
        elif name == "agentops__recurring_list" and self._exact_https_read(
                name, arguments, routes, "recurring_list", RECURRING_LIST, "ledger_pages"):
            read_operation, read_tool = RECURRING_LIST, "recurring_list"
        elif name == "agentops__workspace_session_status" and self._exact_https_read(
                name, arguments, routes, "workspace_session_status", WORKSPACE_STATUS, "workspace_status"):
            read_operation, read_tool = WORKSPACE_STATUS, "workspace_session_status"
        elif name == "agentops__observe" and self._exact_https_read(
                name, arguments, routes, "observe", OBSERVE_SUMMARY, "observe_summary"):
            read_operation, read_tool = OBSERVE_SUMMARY, "observe"
        elif name == "agentops__daily_health_status" and self._exact_https_read(
                name, arguments, routes, "daily_health_status", DAILY_HEALTH_STATUS, "daily_health"):
            read_operation, read_tool = DAILY_HEALTH_STATUS, "daily_health_status"
        elif name == "repo__github_workflow_list" and self._exact_https_read(
                name, arguments, routes, "github_workflow_list", WORKFLOW_LIST, "repo_reads", provider="repo"):
            read_provider, read_operation, read_tool = "repo", WORKFLOW_LIST, "github_workflow_list"
        elif name == "repo__issue" and self._exact_https_read(
                name, arguments, routes, "issue", REPO_ISSUE, "repo_reads", provider="repo"):
            read_provider, read_operation, read_tool = "repo", REPO_ISSUE, "issue"
        elif name == "repo__github_workflow_health" and self._exact_https_read(
                name, arguments, routes, "github_workflow_health", WORKFLOW_HEALTH, "repo_reads", provider="repo"):
            read_provider, read_operation, read_tool = "repo", WORKFLOW_HEALTH, "github_workflow_health"
        elif name == "repo__reviews" and self._exact_https_read(
                name, arguments, routes, "reviews", REVIEW_SUMMARY, "repo_reads", provider="repo"):
            read_provider, read_operation, read_tool = "repo", REVIEW_SUMMARY, "reviews"
        elif name == "repo__pr" and self._exact_https_read(
                name, arguments, routes, "pr", REPO_PR, "repo_reads", provider="repo"):
            read_provider, read_operation, read_tool = "repo", REPO_PR, "pr"
        elif name == "repo__context" and self._exact_https_read(
                name, arguments, routes, "context", REPO_CONTEXT_CHECKS, "repo_reads", provider="repo"):
            read_provider, read_operation, read_tool = "repo", REPO_CONTEXT_CHECKS, "context"
        exact_cancel = (self.canonical and name == "agentops__task_cancel"
                        and type(arguments) is dict and arguments.get("node") == "gway-001"
                        and getattr(channel, "task_cancel", False) is True)
        if exact_cancel:
            from .mcp_node_routing import selected_route
            try:
                selected, _ = selected_route(routes[name], name, arguments)
                exact_cancel = selected[:4] == ("gway-001", "agentops", "task_cancel", "execute")
            except (KeyError, FederationError):
                exact_cancel = False
        if read_operation or exact_cancel:
            # Run after the public admission and canonical node selection.
            # An exact lookup keeps read-only worker semantics even when the
            # caller was admitted through the existing execute-shaped SSH verb.
            def invoke(node, request, *, trusted_scope):
                from .agentops_status_channel import NotDispatched
                from .mcp_https_read_contract import TASK_CANCEL, execute_request
                target = (request["provider"], request["tool"])
                if node == "gway-001":
                    if (read_operation and target == (read_provider, read_tool)
                            and (trusted_scope, request["operation"]) in
                            (("read", "provider_read"), ("execute", "provider_call"))):
                        try:
                            return channel.call(read_operation, request["arguments"])
                        except NotDispatched:
                            from .mcp_perf_profile import no_https_worker
                            no_https_worker()
                    if (exact_cancel and target == ("agentops", "task_cancel")
                            and trusted_scope == "execute" and request["operation"] == "provider_call"):
                        try:
                            execute_request(TASK_CANCEL, request["arguments"], trusted_scope=trusted_scope)
                        except ValueError:
                            pass  # Preserve the original provider's error contract.
                        else:
                            try:
                                return channel.call(TASK_CANCEL, request["arguments"], trusted_scope=trusted_scope)
                            except NotDispatched:
                                from .mcp_perf_profile import no_https_worker
                                no_https_worker()
                # Original scope and verb, only before the HTTPS worker has received work.
                return self.transport.invoke(node, request, trusted_scope=trusted_scope)

        return route_provider_call(routes, name, arguments,
                                   authorized_scope=authorized_scope,
                                   invoke=invoke,
                                   verified_principal=verified_principal,
                                   invoke_principal=getattr(self.transport, "invoke_principal", None))


def federated_tool_result(selected, *, provider=None):
    """Preserve bounded MCP images; keep all existing text provider output unchanged.

    The gateway historically wraps provider results as JSON text. Only a
    well-formed, single JPEG image travels as actual MCP image content.
    An optional bounded structuredContent map adds only capture coordinates.
    """
    import json

    if provider == "tabletop" and type(selected) is dict and selected.get("isError") is True:
        # A write with no verified response must not look like a successful tool call.
        content = selected.get("content")
        if (type(content) is not list or len(content) != 1 or type(content[0]) is not dict
                or content[0].get("type") != "text" or type(content[0].get("text")) is not str):
            raise ValueError("invalid_tabletop_error")
        return {"isError": True, "content": [{"type": "text", "text": content[0]["text"]}]}

    if provider == "arthexis":
        # Authenticated route identity, never a caller argument.
        if type(selected) is not dict or type(selected.get("isError")) is not bool:
            raise ValueError("invalid_drive_result")
        error = selected["isError"]
        expected = {"content", "isError"} if error else {"content", "structuredContent", "isError"}
        if set(selected) != expected or type(selected["content"]) is not list or len(selected["content"]) != 1:
            raise ValueError("invalid_drive_result")
        item = selected["content"][0]
        if (type(item) is not dict or set(item) != {"type", "text"} or item["type"] != "text"
                or type(item["text"]) is not str or len(item["text"].encode()) > 128 * 1024):
            raise ValueError("invalid_drive_result")
        if not error:
            value = selected["structuredContent"]
            if type(value) is not dict or json.loads(item["text"]) != value:
                raise ValueError("invalid_drive_result")
        return selected

    if (type(selected) is dict and type(selected.get("content")) is list
            and any(type(item) is dict and item.get("type") == "image"
                    for item in selected["content"])):
        validate_capture_image(selected)
        return selected
    result = {"content": [{"type": "text", "text": json.dumps(selected, separators=(",", ":"))}]}
    # Keep the legacy nested text shape, but do not report provider errors
    # as successful tool calls on the outer MCP envelope.
    if type(selected) is dict and selected.get("isError") is True:
        result["isError"] = True
    return result


def validate_capture_image(selected):
    """Validate the same JPEG contract at both transport and MCP boundaries."""
    import base64

    if type(selected) is not dict or type(selected.get("content")) is not list:
        raise ValueError("invalid_provider_image")
    if set(selected) not in ({"content"}, {"content", "structuredContent"}) or len(selected["content"]) != 1:
        raise ValueError("invalid_provider_image")
    if "structuredContent" in selected:
        metadata = selected["structuredContent"]
        if type(metadata) is not dict or set(metadata) != {
                "native_width", "native_height", "capture_width",
                "capture_height", "scale_x", "scale_y"}:
            raise ValueError("invalid_provider_image")
        for field in ("native_width", "native_height", "capture_width", "capture_height"):
            value = metadata[field]
            if type(value) is not int or not 0 < value <= 4096:
                raise ValueError("invalid_provider_image")
        if metadata["capture_width"] != 480 or metadata["capture_height"] % 2:
            raise ValueError("invalid_provider_image")
        for axis, native, capture in (("x", "native_width", "capture_width"),
                                      ("y", "native_height", "capture_height")):
            value = metadata["scale_" + axis]
            if type(value) not in (float, int) or not 0 < value <= 4096 or (
                    abs(value - metadata[native] / metadata[capture]) > 1e-9):
                raise ValueError("invalid_provider_image")
    item = selected["content"][0]
    if type(item) is not dict or set(item) != {"type", "mimeType", "data"} or (
            item["type"] != "image" or item["mimeType"] != "image/jpeg"
            or type(item["data"]) is not str or len(item["data"]) > 190_000):
        raise ValueError("invalid_provider_image")
    try:
        payload = base64.b64decode(item["data"], validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError("invalid_provider_image") from exc
    if not 0 < len(payload) <= 140_000 or not payload.startswith(b"\xff\xd8"):
        raise ValueError("invalid_provider_image")
