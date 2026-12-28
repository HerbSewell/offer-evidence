"""Offline regression: caught HTTPError bodies must be closed without reading."""
import gc
import io
import unittest
import urllib.error
import warnings

from test_offerevidence import oe, KEY, Opener

MARKER = "synthetic-body-reason-for-cleanup-test"


class TrackingBody(io.BytesIO):
    def __init__(self, *, fail_close=False):
        super().__init__(b"fictional provider body")
        self.close_calls = 0
        self.read_calls = 0
        self.fail_close = fail_close

    def read(self, *args, **kwargs):
        self.read_calls += 1
        return super().read(*args, **kwargs)

    def close(self):
        self.close_calls += 1
        super().close()
        if self.fail_close:
            raise OSError(MARKER)


class HttpCleanupTests(unittest.TestCase):
    def test_every_http_status_closes_body_without_reading_and_never_retries(self):
        payload = oe.exa_payload("public fixture", None, None, 1)
        for code in (302, 401, 402, 403, 429, 500):
            with self.subTest(code=code):
                body = TrackingBody()
                error = urllib.error.HTTPError(oe.EXA_SEARCH, code, MARKER, {}, body)
                opener = Opener(error=error)
                try:
                    with self.assertRaises(oe.EvidenceError) as ctx:
                        oe.exa_search_once(payload, KEY, opener=opener)
                    self.assertEqual(len(opener.calls), 1)
                    self.assertEqual(body.read_calls, 0)
                    self.assertEqual(body.close_calls, 1)
                    self.assertTrue(body.closed)
                    expected = ("Exa credit/budget exhausted or inaccessible (402); no retry"
                                if code == 402 else f"Exa HTTP {code} — no retry")
                    self.assertEqual(str(ctx.exception), expected)
                    self.assertNotIn(MARKER, str(ctx.exception))
                finally:
                    # Prevent a failing red control itself from leaking a fixture body.
                    if not body.closed:
                        error.close()

    def test_cleanup_failure_is_sanitized_without_retrying(self):
        payload = oe.exa_payload("public fixture", None, None, 1)
        body = TrackingBody(fail_close=True)
        error = urllib.error.HTTPError(oe.EXA_SEARCH, 429, MARKER, {}, body)
        opener = Opener(error=error)
        try:
            with self.assertRaisesRegex(oe.EvidenceError, "^Exa HTTP 429 response cleanup failed — no retry$") as ctx:
                oe.exa_search_once(payload, KEY, opener=opener)
            self.assertEqual(len(opener.calls), 1)
            self.assertEqual(body.close_calls, 1)
            self.assertEqual(body.read_calls, 0)
            self.assertNotIn(MARKER, str(ctx.exception))
        finally:
            if not body.closed:
                try:
                    error.close()
                except OSError:
                    pass

    def test_garbage_collection_does_not_disclose_http_error_reason(self):
        payload = oe.exa_payload("public fixture", None, None, 1)

        def probe():
            opener = Opener(error=urllib.error.HTTPError(
                oe.EXA_SEARCH, 401, MARKER, {}, None))
            with self.assertRaisesRegex(oe.EvidenceError, "^Exa HTTP 401 — no retry$"):
                oe.exa_search_once(payload, KEY, opener=opener)
            self.assertEqual(len(opener.calls), 1)

        # Observe, do not globally suppress, the precise 3.14+ destructor
        # warning which can contain the upstream reason when an error is leaked.
        with warnings.catch_warnings(record=True) as records:
            warnings.simplefilter("always", ResourceWarning)
            probe()
            gc.collect()
        self.assertFalse(any(issubclass(w.category, ResourceWarning)
                             and MARKER in str(w.message) for w in records))


if __name__ == "__main__":
    unittest.main()
