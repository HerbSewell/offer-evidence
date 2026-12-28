"""Newly reconstructed targeted offline controls for the historical native fix.

These are NOT the lost historical 40+4 test bytes. Test synthetic Unicode
and disclosure markers only; no live transport or provider credentials.
"""
import contextlib
import io
import itertools
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_offerevidence import oe, row, audit, FACT, DOM, T, EARLY, LATE, KEY, Opener
from test_scope import scoped, UK, US

ROOT = Path(__file__).resolve().parents[1]
GOOD = "Café – Ελληνικά 文 😀"
BAD = ("\ud800", "\udfff", "\udc80")
URL = "https://demo.example/a"


def results(items, **kwargs):
    return oe.normalize_exa_results({"results": list(items)}, oe.parse_time(T), **kwargs)


class UnicodeIntake(unittest.TestCase):
    def test_raw_surrogates_all_url_components_rejected(self):
        for s in BAD:
            for raw in (URL + s, URL + "#" + s, URL + "?offer=" + s,
                        URL + "?" + s + "=offer", "https://demo" + s + ".example/a",
                        URL + "?utm_drop=" + s):
                with self.subTest(raw=ascii(raw)), self.assertRaisesRegex(oe.EvidenceError, "^invalid URL$"):
                    oe.canonical_url(raw)

    def test_escaped_surrogates_benefit_and_review_note_rejected(self):
        for s in BAD:
            for r in (row({**FACT, "benefit": "fiction" + s}),
                      row(note="fiction" + s)):
                # Escaped isolated surrogates are legal JSON syntax accepted by
                # Python's decoder; do not mistake successful parse for safe text.
                recovered = oe.strict_json(json.dumps(r))
                with self.assertRaisesRegex(oe.EvidenceError, "^invalid (benefit|review note)$"):
                    oe.normalize_record(recovered)
        for s in ("\x01", "\u200e"):
            with self.assertRaises(oe.EvidenceError):
                oe.bounded_text(s, 10, "fiction")

    def test_malformed_public_query_never_reaches_mock_transport(self):
        # Even a direct library caller bypassing plan-exa must validate payload.
        p = oe.exa_payload("fixture", None, None, 1)
        op = Opener()
        for s in BAD:
            with self.assertRaisesRegex(oe.EvidenceError, "^invalid public search query$"):
                oe.exa_payload("fiction" + s, None, None, 1)
            with self.assertRaisesRegex(oe.EvidenceError, "^invalid public search query$"):
                oe.exa_search_once({**p, "query": "fiction" + s}, KEY, opener=op)
        self.assertEqual(op.calls, [])

    def test_valid_unicode_not_overfiltered(self):
        self.assertEqual(oe.strict_json('"\\ud83d\\ude00"'), "😀")
        self.assertEqual(oe.bounded_text(GOOD + "\t", 100, "fiction"), GOOD + "\t")
        self.assertEqual(oe.exa_payload(GOOD, None, None, 1)["query"], GOOD)
        self.assertEqual(oe.canonical_url("https://demo.example/café?offer=文&offer=😀&utm_test=x"),
                         "https://demo.example/café?offer=%E6%96%87&offer=%F0%9F%98%80")
        r = audit(row({**FACT, "benefit": GOOD}, note=GOOD))[0]
        self.assertEqual(r["status"], "FREE_CANDIDATE")
        self.assertEqual(r["facts"]["benefit"], GOOD)
        self.assertEqual(r["proof_by_field"]["benefit"][0]["review_note"], GOOD)
        self.assertEqual(results([{"url":URL,"title":GOOD}])[0]["title"], GOOD)


class DuplicateDiscovery(unittest.TestCase):
    def test_conflicting_titles_unknown_in_both_orders(self):
        a = {"url": URL+"?utm_source=fiction", "title": "First", "publishedDate": EARLY}
        b = {"url": URL, "title": "Second", "publishedDate": EARLY}
        x, y = results((a,b)), results((b,a))
        self.assertEqual(x,y)
        self.assertEqual(len(x),1)
        self.assertIsNone(x[0]["title"])
        self.assertEqual(x[0]["search_supplied_published_at"], EARLY)

    def test_valid_title_survives_missing_malformed_or_secret_duplicate(self):
        good = {"url":URL,"title":GOOD,"publishedDate":EARLY}
        for title in (None, 123, "x"*301, "a\x00", "a\u200f", "a"+BAD[0], KEY):
            other = {"url":URL+"?utm_medium=x","title":title,"publishedDate":EARLY}
            for order in ((good,other),(other,good)):
                r = results(order,secret=KEY)
                self.assertEqual(len(r),1)
                self.assertEqual(r[0]["title"],GOOD)
                self.assertNotIn(KEY,json.dumps(r))
        absent = {"url":URL,"publishedDate":EARLY}
        self.assertEqual(results((absent,good)),results((good,absent)))

    def test_invalid_titles_filtered_and_malformed_urls_dropped(self):
        items = ([{"url":URL+str(i),"title":s} for i,s in enumerate(
                     ("a\x01","a\u200f","a"+BAD[0],"a"+BAD[1],"x"*301,[],None))]
                 + [{"url":URL+BAD[2],"title":"Unusable path"}])
        r = results(items)
        self.assertEqual(len(r),7)
        self.assertTrue(all(x["title"] is None for x in r))
        # Output must encode strictly, not escape or replace a retained surrogate.
        json.dumps(r,ensure_ascii=False).encode("utf8","strict")

    def test_three_duplicate_permutations_do_not_restore_conflicting_time_or_title(self):
        a = {"url":URL,"title":"First","publishedDate":EARLY}
        b = {"url":URL+"?utm_source=x","title":"Second","publishedDate":T}
        c = {"url":URL+"?fbclid=x","title":"First","publishedDate":EARLY}
        expected = results((a,b,c))
        self.assertIsNone(expected[0]["title"])
        self.assertIsNone(expected[0]["search_supplied_published_at"])
        for order in itertools.permutations((a,b,c)):
            self.assertEqual(results(order),expected)

    def test_matching_title_different_time_keeps_title_not_time(self):
        a = {"url":URL,"title":GOOD,"publishedDate":EARLY}
        for proposed in (T,LATE,None,"2026-12-24"):
            b = {"url":URL,"title":GOOD,"publishedDate":proposed}
            for order in ((a,b),(b,a)):
                r = results(order)
                self.assertEqual(r[0]["title"],GOOD)
                self.assertIsNone(r[0]["search_supplied_published_at"])

    def test_material_offer_identity_and_secrets_unchanged(self):
        items = [
            {"url":URL+"?offer=uk&utm_source=x","title":"UK"},
            {"url":URL+"?offer=us","title":"US"},
            {"url":URL+"?offer=uk&offer=us","title":"Multiple A"},
            {"url":URL+"?offer=us&offer=uk","title":"Multiple B"},
            {"url":URL+"?offer=uk&fbclid=x","title":"UK","highlights":[KEY]},
            {"url":URL+"?token="+KEY,"title":"Ignore"},
            {"url":URL+"/"+KEY,"title":"Ignore"},
            {"url":"https://other.example/a","title":"Ignore"}
        ]
        r = results(items,secret=KEY,domains=["demo.example"])
        self.assertEqual(r,results(reversed(items),secret=KEY,domains=["demo.example"]))
        self.assertEqual({x["url"] for x in r},{
            URL+"?offer=uk", URL+"?offer=us", URL+"?offer=uk&offer=us",URL+"?offer=us&offer=uk"})
        self.assertTrue(all(x["kind"]=="discovery_only" and x["historical_index_availability"]=="unknown" for x in r))
        self.assertNotIn(KEY,json.dumps(r))
        self.assertNotIn("highlights",json.dumps(r))


class UnicodeOutput(unittest.TestCase):
    def test_jsonl_prevalidates_entire_stream_no_partial_writes(self):
        for body in ({"title":BAD[0]}, {BAD[1]:"value"}, {"nested":[{"s":BAD[2]}]}):
            binary = io.BytesIO()
            stream = io.TextIOWrapper(binary,encoding="utf8",errors="strict",write_through=True)
            with contextlib.redirect_stdout(stream):
                with self.assertRaisesRegex(oe.EvidenceError,"^invalid Unicode scalar in JSONL output$"):
                    oe.write_jsonl(iter([{"title":GOOD},body]))
            self.assertEqual(binary.getvalue(),b"")
            stream.detach()

    def test_jsonl_valid_output_no_replacement(self):
        rows = [{"title":GOOD},{"value":"中文", "n":3}]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            oe.write_jsonl(iter(rows))
        b = buf.getvalue().encode("utf8","strict")
        self.assertIn("😀".encode("utf8"),b)
        self.assertEqual([json.loads(s) for s in b.splitlines()],rows)
        self.assertTrue(b.endswith(b"\n"))
        zero = io.StringIO()
        with contextlib.redirect_stdout(zero):
            oe.write_jsonl([])
        self.assertEqual(zero.getvalue(),"")

    def test_malformed_cli_audit_all_rows_validated_before_output(self):
        good = row({**FACT,"benefit":GOOD},note=GOOD)
        draft = row({"eligibility":"eligible"},note="fiction"+BAD[0],offer="other")
        invalids = [json.dumps(draft).encode(),
                    json.dumps(row({"benefit":"fiction"+BAD[1]},offer="other")).encode(),
                    json.dumps(row(url=URL+BAD[2],offer="other")).encode(),
                    b'{"provider":"demo","provider":"other","facts":{}}',
                    b'{"fiction": "\xff"}']
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            d=Path(tmp);records=d/"rows.jsonl"; domains=d/"domains.json"
            domains.write_text(json.dumps(DOM),encoding="utf8")
            args=["audit","--records",str(records),"--domains",str(domains),"--as-of",T]
            with patch("offerevidence.exa_search_once") as call:
                for bad in invalids:
                    records.write_bytes(json.dumps(good).encode()+b"\n"+bad+b"\n")
                    for mode in ("text","json"):
                        with contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()) as err:
                            status=oe.main(args+["--format",mode])
                        self.assertEqual(status,2)
                        self.assertEqual(out.getvalue(),"")
                        self.assertTrue(err.getvalue().startswith("OfferEvidence: "))
                        self.assertNotIn("Traceback",err.getvalue())
                        self.assertNotIn(str(records),err.getvalue())
                        self.assertNotIn("fiction",err.getvalue())
                call.assert_not_called()

    def test_import_exa_cli_sanitizes_malformed_discovery_metadata(self):
        raw={"results":[{"url":URL, "title":GOOD},
                        {"url":URL+"?utm_source=x","title":BAD[0]},
                        {"url":URL+"/bad", "title":BAD[1]},
                        {"url":URL+BAD[2], "title":"Invalid path"}]}
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            source=Path(tmp)/"mock.json";source.write_text(json.dumps(raw),encoding="utf8")
            with patch("offerevidence.exa_search_once") as call,contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()) as err:
                code=oe.main(["import-exa","--file",str(source),"--observed-at",T])
                call.assert_not_called()
            self.assertEqual(code,0,err.getvalue())
            observed=[json.loads(s) for s in out.getvalue().splitlines()]
            out.getvalue().encode("utf8","strict")
            self.assertEqual(len(observed),2)
            self.assertEqual([x["title"] for x in observed],[GOOD,None])
            self.assertEqual(err.getvalue(),"")


class CombinedScopeTimingInteractions(unittest.TestCase):
    def test_tracking_duplicate_cannot_restore_stale_unscoped_offer_or_lead(self):
        older = row({**FACT,"benefit":GOOD},url=URL+"?utm_source=old",note=GOOD,observed=EARLY)
        latest = row({"cost_usd":0},url=URL+"?utm_source=new",note="UK only",observed=T)
        duplicate = row({"cost_usd":0},url=URL,note="UK only",observed=T)
        other = row({"eligibility":"eligible"},url=URL+"?offer=us",note="US only",observed=T,observer="user")
        cases=(older,latest,other,duplicate)
        for order in (cases,cases[::-1]):
            r=audit(*order)[0]
            self.assertEqual(r["status"],"NEEDS_EVIDENCE")
            self.assertIn("scope",r["missing_fields"])
            self.assertEqual(r["facts"],{})
            self.assertEqual(r["proof_by_field"],{})
            self.assertFalse(r["expiry_known"])
            self.assertEqual(len(r["sources"]),3)
            self.assertEqual(len(r["unscoped_observations"]),2)
            self.assertIsNone(r["timing"]["lead_seconds"])
            self.assertEqual(r["timing"]["scope_comparability"],"unresolved")
            self.assertEqual(r["timing"]["first_scout_observed"],EARLY)
            self.assertEqual(r["timing"]["first_user_observed"],T)

    def test_same_explicit_scope_completes_and_other_scope_same_url_stays_separate(self):
        a=scoped({k:v for k,v in FACT.items() if k!="eligibility"},scope=UK,url=URL+"?utm_source=uk",note=GOOD,observed=EARLY)
        b=scoped({"eligibility":"eligible"},scope=UK,url=URL+"?offer=uk",note=GOOD,observed=T,observer="user")
        c=scoped({"eligibility":"ineligible"},scope=US,url=URL+"?utm_source=us",note=GOOD,observed=T,observer="user")
        for order in ((a,b,c),(c,b,a)):
            by_scope={r["scope"]:r for r in audit(*order)}
            self.assertEqual(set(by_scope),{UK,US})
            self.assertEqual(by_scope[UK]["status"],"FREE_CANDIDATE")
            self.assertEqual(by_scope[UK]["timing"]["lead_seconds"],86400)
            self.assertEqual(by_scope[US]["status"],"INELIGIBLE")
            self.assertIsNone(by_scope[US]["timing"]["lead_seconds"])
            self.assertNotIn("scope_comparability",by_scope[UK]["timing"])

    def test_malformed_duplicate_never_contributes_partial_facts_or_timing(self):
        a=scoped({k:v for k,v in FACT.items() if k!="eligibility"},scope=UK,url=URL,note=GOOD)
        b=scoped({"eligibility":"eligible"},scope=UK,url=URL+"?offer=uk",note=GOOD,observed=T,observer="user")
        self.assertEqual(audit(a,b)[0]["status"],"FREE_CANDIDATE")
        malformed=scoped({"eligibility":"eligible"},scope=UK,url=URL+"?offer=uk&utm_source=x",note=BAD[0],observed=T,observer="user")
        for order in ((a,b,malformed),(malformed,b,a)):
            with self.assertRaisesRegex(oe.EvidenceError,"^invalid review note$"):
                audit(*order)


if __name__=="__main__":
    unittest.main()
