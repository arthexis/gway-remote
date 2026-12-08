import http.client
import io
import unittest
import urllib.error
from unittest.mock import patch

from gway_remote.github_health_watch import GitHubReadOnly


def http_error(code):
    return urllib.error.HTTPError("https://api.github.com", code, "error", {}, None)


class RetryTests(unittest.TestCase):
    def get(self, outcomes):
        with patch("urllib.request.urlopen", side_effect=outcomes) as call, patch("time.sleep") as sleep:
            result = GitHubReadOnly("test").get("/test")
            return result, call.call_count, sleep.call_count

    def test_recovers_http_and_incomplete_read(self):
        self.assertEqual(self.get([http_error(502), http.client.IncompleteRead(b"x"), io.BytesIO(b"{}")]), ({}, 3, 2))

    def test_recovers_timeout(self):
        self.assertEqual(self.get([TimeoutError(), io.BytesIO(b"[]")]), ([], 2, 1))

    def test_nonretryable(self):
        for code in (401, 403, 404, 429):
            with self.subTest(code=code), patch("urllib.request.urlopen", side_effect=http_error(code)) as call:
                with self.assertRaises(urllib.error.HTTPError):
                    GitHubReadOnly("test").get("/test")
                self.assertEqual(call.call_count, 1)

    def test_exhausted(self):
        with patch("urllib.request.urlopen", side_effect=http_error(503)) as call, patch("time.sleep"):
            with self.assertRaises(urllib.error.HTTPError):
                GitHubReadOnly("test").get("/test")
            self.assertEqual(call.call_count, 3)

    def test_deadline(self):
        with patch("time.monotonic", side_effect=[0, 0, 30]), patch("urllib.request.urlopen", side_effect=TimeoutError()) as call:
            with self.assertRaises(TimeoutError):
                GitHubReadOnly("test").get("/test")
            self.assertEqual(call.call_count, 1)
