"""Offline regressions; no network, real account, or secrets."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import urllib.error

import offerevidence as oe

ROOT = Path(__file__).resolve().parents[1]
T = "2026-12-24T12:00:00Z"
EARLY = "2026-12-23T12:00:00Z"
LATE = "2026-12-26T12:00:00Z"
KEY = "synthetic-test-key-not-real"
DOM = {"demo": ["demo.example"]}
FACT = {
    "benefit": "100 synthetic requests", "cost_usd": 0, "requires_card": False,
    "auto_renew": False, "overage_possible": False, "eligibility": "eligible",
    "data_use": "normal", "active_at_observation": True, "claim_window": "dated",
    "starts_at": EARLY, "ends_at": LATE,
}

def row(facts=None, url="https://demo.example/free", observed=EARLY, observer="scout",
        kind="primary", note="Reviewed fictional fixture only.", offer="promo"):
    s = {"url": url, "kind": kind, "observer": observer, "observed_at": observed, "review_note": note}
    return {"provider": "demo", "offer": offer, "source": s,
            "facts": dict(FACT if facts is None else facts)}

def audit(*rows, cutoff=T, seen=None):
    return oe.consolidate(list(rows), DOM, oe.parse_time(cutoff), seen)

class EvidenceTests(unittest.TestCase):
    def test_all_required_candidate_and_proof(self):
        result = audit(row())[0]
        self.assertEqual(result["status"], "FREE_CANDIDATE")
        self.assertEqual(result["proof_by_field"]["cost_usd"][0]["review_note"], "Reviewed fictional fixture only.")
        self.assertIsNone(result["timing"]["lead_seconds"])

    def test_only_reviewed_exact_primary_host_can_classify(self):
        for url in ("https://demo.example.attacker.example/free", "https://sub.demo.example/free"):
            with self.subTest(url=url):
                self.assertEqual(audit(row(url=url))[0]["status"], "UNVERIFIED")
        self.assertEqual(audit(row(kind="discovery"))[0]["status"], "UNVERIFIED")
        self.assertEqual(audit(row(note=None))[0]["status"], "UNVERIFIED")

    def test_missing_unknown_not_silently_false(self):
        for field in oe.REQUIRED_FIELDS:
            with self.subTest(field=field):
                f = dict(FACT); f.pop(field)
                self.assertEqual(audit(row(f))[0]["status"], "NEEDS_EVIDENCE")
        for field in ("eligibility", "data_use", "claim_window"):
            f = dict(FACT); f[field] = "unknown"
            self.assertEqual(audit(row(f))[0]["status"], "NEEDS_EVIDENCE")

    def test_conflicting_sources_and_new_revision(self):
        first = row()
        second = row({"requires_card": True}, "https://demo.example/terms")
        r = audit(first, second)[0]
        self.assertEqual(r["status"], "CONFLICT")
        self.assertEqual({v["value"] for v in r["conflicts"]["requires_card"]}, {True, False})
        revised = row({"requires_card": False}, "https://demo.example/terms", T)
        self.assertEqual(audit(first, second, revised)[0]["status"], "FREE_CANDIDATE")

    def test_same_url_newest_overrides_missing_old_fields(self):
        self.assertEqual(audit(row(), row({"eligibility": "unknown"}, observed=T))[0]["status"], "NEEDS_EVIDENCE")
        self.assertEqual(audit(row(), row({"cost_usd": 19.0}, observed=T))[0]["status"], "COST_OR_OBLIGATION")

    def test_tie_preserves_conflict_and_numeric_cost_equal(self):
        same = dict(FACT); same["cost_usd"] = 0.0
        self.assertEqual(audit(row(), row(same, "https://demo.example/terms"))[0]["status"], "FREE_CANDIDATE")
        changed = dict(FACT); changed["auto_renew"] = True
        self.assertEqual(audit(row(), row(changed))[0]["status"], "CONFLICT")

    def test_later_observations_not_retroactive(self):
        after = row({"cost_usd": 99}, observed=LATE)
        self.assertEqual(audit(after), [])
        self.assertEqual(audit(row(), after)[0]["status"], "FREE_CANDIDATE")

    def test_expiry_exact_timezone_boundary(self):
        f = dict(FACT); f["ends_at"] = "2026-12-24T07:00:00-05:00"
        self.assertEqual(audit(row(f))[0]["status"], "EXPIRED")
        self.assertEqual(audit(row(f), cutoff="2026-12-24T11:59:59Z")[0]["status"], "FREE_CANDIDATE")

    def test_not_started_and_unavailable(self):
        f = dict(FACT); f["starts_at"] = "2026-12-25T00:00:00Z"; f["active_at_observation"] = False
        self.assertEqual(audit(row(f))[0]["status"], "NOT_STARTED")
        f["starts_at"] = EARLY
        self.assertEqual(audit(row(f))[0]["status"], "UNAVAILABLE")

    def test_dated_without_expiry_unknown_ongoing_explicit(self):
        f = dict(FACT); f.pop("ends_at")
        self.assertEqual(audit(row(f))[0]["status"], "NEEDS_EVIDENCE")
        f["claim_window"] = "ongoing"
        r = audit(row(f))[0]
        self.assertEqual(r["status"], "FREE_CANDIDATE")
        self.assertFalse(r["expiry_known"])
        f["ends_at"] = LATE
        self.assertEqual(audit(row(f))[0]["status"], "CONFLICT")

    def test_billing_conditions_and_training(self):
        for f in ({"cost_usd": 0.01}, {"requires_card": True}, {"auto_renew": True}, {"overage_possible": True}):
            self.assertEqual(audit(row({**FACT, **f}))[0]["status"], "COST_OR_OBLIGATION")
        self.assertEqual(audit(row({**FACT, "eligibility": "ineligible"}))[0]["status"], "INELIGIBLE")
        self.assertEqual(audit(row({**FACT, "data_use": "training"}))[0]["status"], "REVIEW_DATA_USE")

    def test_recorded_lead_is_not_delivery_or_missing_miss(self):
        first = row(kind="discovery")
        seen = {("demo", "promo"): oe.parse_time(T)}
        r = audit(first, seen=seen)[0]
        self.assertEqual(r["status"], "UNVERIFIED")
        self.assertEqual(r["timing"]["lead_seconds"], 86400)
        earlier = {("demo", "promo"): oe.parse_time("2026-12-23T11:59:59Z")}
        time = audit(first, seen=earlier)[0]["timing"]
        self.assertEqual(time["lead_seconds"], -1)
        self.assertEqual(time["first_recorded_observation"], "2026-12-23T11:59:59Z")
        self.assertEqual(time["first_evidence_row_observed"], EARLY)
        self.assertEqual(audit(first)[0]["timing"]["comparison"], "unknown_not_a_miss")

    def test_duplicate_observation_and_separate_offer_key(self):
        r = row()
        self.assertEqual(len(audit(r, r)[0]["sources"]), 1)
        self.assertEqual(len(audit(r, row(offer="another"))), 2)
        tracked = row(url="https://demo.example/free?utm_source=test")
        self.assertEqual(len(audit(r, tracked)[0]["sources"]), 1)

    def test_timestamps_precision_timezone_overflow(self):
        for value in ("2026-12-24", "2026-12-24T12:00", "2026-12-24T12:00:00",
                      "2026-12-24T12:00Z", "0001-01-01T00:00:00+01:00",
                      "9999-12-31T23:59:00-01:00"):
            with self.subTest(value=value), self.assertRaises(oe.EvidenceError):
                oe.parse_time(value)
        self.assertEqual(oe.iso(oe.parse_time("2026-12-24T07:00:00-05:00")), T)
        r = row(); r["source"]["published_at"] = LATE
        with self.assertRaises(oe.EvidenceError): audit(r)

    def test_bad_cost_and_record_shape(self):
        for val in (-1, True, float("inf"), float("nan"), 10**500):
            with self.subTest(val=type(val)), self.assertRaises(oe.EvidenceError):
                oe.normalize_facts({"cost_usd": val})
        for bad in ({"fact": "x"}, {"requires_card": "false"}, {"ends_at": "2026-12-24"}):
            with self.assertRaises(oe.EvidenceError): oe.normalize_facts(bad)

    def test_json_duplicate_and_nonfinite(self):
        for bad in ('{"requires_card": false, "requires_card": true}', '{"cost_usd":NaN}', '{"cost_usd":Infinity}'):
            with self.assertRaises(oe.EvidenceError): oe.strict_json(bad)

    def test_urls_distinguish_offer_parameters_and_case(self):
        self.assertEqual(oe.canonical_url("https://DEMO.EXAMPLE:443/Free?utm_test=a&offer=a&offer=b#terms"),
                         "https://demo.example/Free?offer=a&offer=b")
        self.assertNotEqual(oe.canonical_url("https://demo.example/Free"), oe.canonical_url("https://demo.example/free"))
        for u in ("http://demo.example/free", "https://user:pw@demo.example/free", "https://localhost/no",
                  "https://127.0.0.1/no", "https://8.8.8.8/no", "https://0x7f.0.0.1/no",
                  "https://demo.example:9000/no", "https://demo.example/?key=synthetic",
                  "https://demo.example/?X-Amz-Signature=synthetic", "https://demo.example/?X-Goog-Signature=synthetic",
                  "https://demo.example/?code=synthetic", "https://demo.example/%73ession/synthetic"):
            with self.subTest(url=u), self.assertRaises(oe.EvidenceError): oe.canonical_url(u)

    def test_public_fixture_no_sponsorship_claim(self):
        domains = oe.domains_config(oe.strict_json((ROOT/"examples/domains.json").read_text()))
        results = oe.consolidate(oe.load_jsonl(ROOT/"examples/public-metadata.jsonl"), domains,
                                 oe.parse_time("2026-12-24T14:12:00Z"))
        self.assertEqual(len(results), 2)
        self.assertNotIn("FREE_CANDIDATE", {r["status"] for r in results})
        self.assertTrue(all(r["timing"]["comparison"] == "unknown_not_a_miss" for r in results))

class Reply:
    def __init__(self, payload=None, status=200, url=oe.EXA_SEARCH, raw=None):
        self.payload = json.dumps(payload or {}).encode() if raw is None else raw
        self.status = status; self.url = url
    def geturl(self): return self.url
    def read(self, size): return self.payload[:size]
    def __enter__(self): return self
    def __exit__(self, *args): return False

class Opener:
    def __init__(self, reply=None, error=None):
        self.calls = []; self.reply = reply; self.error = error
    def open(self, request, timeout):
        self.calls.append((request, timeout))
        if self.error: raise self.error
        return self.reply

class AdapterTests(unittest.TestCase):
    def test_exact_lite_payload_and_cap(self):
        p = oe.exa_payload("Find public synthetic developer grants", EARLY, LATE, 3, ["Demo.Example"])
        self.assertEqual(p["type"], "lite")
        self.assertEqual(p["contents"], {"highlights": True})
        self.assertEqual(p["includeDomains"], ["demo.example"])
        self.assertEqual(p["numResults"], 3)
        for count in (0, -1, 11, True):
            with self.assertRaises(oe.EvidenceError): oe.exa_payload("query", None, None, count)
        with self.assertRaises(oe.EvidenceError): oe.exa_payload("query", T, EARLY, 1)

    def test_one_call_exact_endpoint_no_real_request(self):
        payload = oe.exa_payload("public fixture", None, None, 1)
        raw = {"results": [{"url": "https://demo.example/free"}], "costDollars": {"total": 0.004}}
        opener = Opener(Reply(raw))
        self.assertEqual(oe.exa_search_once(payload, KEY, opener=opener), raw)
        self.assertEqual(len(opener.calls), 1)
        req, timeout = opener.calls[0]
        self.assertEqual(req.full_url, oe.EXA_SEARCH)
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), payload)
        self.assertEqual(req.get_header("X-api-key"), KEY)
        self.assertEqual(timeout, 30)
        with self.assertRaises(oe.EvidenceError):
            oe.exa_search_once({**payload, "numResults": 1000}, KEY, opener=opener)
        with self.assertRaises(oe.EvidenceError):
            oe.exa_search_once({**payload, "query": KEY}, KEY, opener=opener)
        self.assertEqual(len(opener.calls), 1)

    def test_http_and_transport_fail_closed_no_retry(self):
        payload = oe.exa_payload("public fixture", None, None, 1)
        for code in (401, 402, 403, 429, 500, 302):
            err = urllib.error.HTTPError(oe.EXA_SEARCH, code, KEY, {}, None)
            opener = Opener(error=err)
            with self.assertRaises(oe.EvidenceError) as ctx:
                oe.exa_search_once(payload, KEY, opener=opener)
            self.assertNotIn(KEY, str(ctx.exception))
            self.assertEqual(len(opener.calls), 1)
        opener = Opener(error=TimeoutError(KEY))
        with self.assertRaises(oe.EvidenceError) as ctx:
            oe.exa_search_once(payload, KEY, opener=opener)
        self.assertNotIn(KEY, str(ctx.exception))
        self.assertEqual(len(opener.calls), 1)

    def test_bad_response_and_redirect_destination(self):
        payload = oe.exa_payload("public fixture", None, None, 1)
        for reply in (Reply(url="https://other.example"), Reply(raw=b"broken"), Reply(raw=b"x"*(oe.MAX_SEARCH_BYTES+1))):
            opener = Opener(reply)
            with self.assertRaises(oe.EvidenceError): oe.exa_search_once(payload, KEY, opener=opener)
            self.assertEqual(len(opener.calls), 1)

    def test_mock_metadata_secret_deduplication_conflict_filter(self):
        raw = {"results": [
            {"url":"https://demo.example/a?utm_medium=test", "title":KEY, "publishedDate":EARLY, "highlights":[KEY]},
            {"url":"https://demo.example/a", "title":"different", "publishedDate":T},
            {"url":"https://demo.example/"+KEY},
            {"url":"https://evil.example/a"},
            {"url":"https://demo.example/date", "publishedDate":"2026-12-24"},
            {"url":"https://demo.example/future","publishedDate":LATE},
            {"url":"https://demo.example/b?api_key="+KEY},
        ]}
        results = oe.normalize_exa_results(raw, oe.parse_time(T), domains=["demo.example"], secret=KEY)
        self.assertEqual(len(results),3)
        self.assertTrue(all(r["kind"]=="discovery_only" and r["historical_index_availability"]=="unknown"
                            and r["search_supplied_published_at"] is None for r in results))
        self.assertNotIn(KEY, json.dumps(results))
        self.assertNotIn("highlights", json.dumps(results))
        with self.assertRaises(oe.EvidenceError): oe.normalize_exa_results(raw, oe.parse_time(T), max_results=1)
        with self.assertRaises(oe.EvidenceError): oe.normalize_exa_results({"results":{}}, oe.parse_time(T))

    def test_receipt_cost_unknown_anomaly_and_sanitized_warnings(self):
        missing = oe.cost_receipt({})
        self.assertIsNone(missing["provider_reported_cost_usd"])
        self.assertIsNone(missing["cost_above_published_estimate"])
        r = oe.cost_receipt({"costDollars":{"total":5}, "notices":[KEY], "warnings":[KEY]})
        self.assertTrue(r["cost_above_published_estimate"])
        self.assertTrue(r["provider_notices_present"])
        self.assertTrue(r["provider_warnings_present"])
        self.assertEqual(r["account_debit"], "unverified")
        self.assertNotIn(KEY,json.dumps(r))
        self.assertFalse(oe.cost_receipt({"costDollars":{"total":0.004}})["cost_above_published_estimate"])

    def test_cli_never_network_offline_or_without_approval(self):
        with patch.dict(os.environ, {"EXA_API_KEY": KEY}), patch("offerevidence.exa_search_once") as call, \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(oe.main(["plan-exa", "--query", "fixture"]),0)
            self.assertEqual(oe.main(["import-exa", "--file", str(ROOT/"examples/exa-mock.json"),
                                      "--observed-at", T]),0)
            self.assertEqual(oe.main(["search-exa", "--query", "fixture"]),2)
            self.assertEqual(oe.main(["audit","--records",str(ROOT/"examples/synthetic.jsonl"),
                                      "--domains",str(ROOT/"examples/domains.json"),"--as-of",T]),0)
            call.assert_not_called()
            self.assertNotIn(KEY, out.getvalue())

if __name__ == "__main__":
    unittest.main()
