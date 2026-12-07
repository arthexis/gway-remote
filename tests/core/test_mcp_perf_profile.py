import contextvars
import json
import unittest
from unittest.mock import patch

from gway_remote import mcp_perf_profile as perf


class ProfileTests(unittest.TestCase):
    def sampled(self, tool, transport, *, fallback=False):
        lines = []
        with patch.object(perf.time, "monotonic_ns", side_effect=[0, 100_000_000]):
            token = perf.start(tool, True)
            if fallback:
                perf.no_https_worker()
            perf.transport(transport)
            perf.finish(token, "ok", 20, 65, emit=lines.append)
        return lines[0]

    def test_only_known_tools_and_explicit_flag_are_sampled(self):
        self.assertIsNone(perf.start("repo__untrusted_customer_secret", True))
        self.assertIsNone(perf.start("repo__context", False))
        row = json.loads(self.sampled("repo__context", "ssh", fallback=True)[len(perf.PREFIX):])
        self.assertEqual(row, {"tool": "repo__context", "transport": "ssh", "ssh_fallback": True,
                               "outcome": "ok", "discovery_ms": 20, "forwarding_ms": 65, "total_ms": 100})

    def test_profile_context_is_isolated_and_resets_after_logging_failure(self):
        token = perf.start("agentops__recurring_list", True)
        contextvars.Context().run(perf.transport, "https")
        lines = []
        perf.finish(token, "not_forwarded", None, None, emit=lines.append)
        self.assertEqual(json.loads(lines[0][len(perf.PREFIX):])["transport"], "none")
        token = perf.start("repo__context", True)
        def error(_):
            raise BrokenPipeError
        perf.finish(token, "ok", None, None, emit=error)
        self.assertIsNone(perf._CURRENT.get())

    def test_report_counts_nearest_rank_p95_errors_and_fallbacks(self):
        valid = json.loads(self.sampled("repo__context", "ssh")[len(perf.PREFIX):])
        lines = [perf.PREFIX + json.dumps({**valid, "total_ms": i + 1, "ssh_fallback": i > 9,
                 "outcome": "transport_error" if i == 19 else "ok"}) for i in range(20)]
        lines += [perf.PREFIX + '{"arguments":"private payload"}',
                  self.sampled("agentops__scheduled_list", "https"), "unrelated row"]
        result = perf.summarize(lines)
        self.assertEqual(result["samples"], 21)
        self.assertEqual(result["rejected"], 1)
        self.assertNotIn("private payload", str(result))
        self.assertEqual(result["tools"][-1], {
            "tool": "repo__context", "transport": "ssh", "calls": 20, "errors": 1,
            "ssh_fallbacks": 10, "p95_total_ms": 19, "p95_discovery_ms": 20, "p95_forwarding_ms": 65,
        })

    def test_refuses_unbounded_windows(self):
        with patch.object(perf, "MAX_ROWS", 2), self.assertRaisesRegex(ValueError, "shorter"):
            perf.summarize([perf.PREFIX + "{"] * 3)
