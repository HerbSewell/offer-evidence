"""Scope-qualified offer observations: offline synthetic red/green controls."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from test_offerevidence import oe,row,audit,FACT,T,EARLY,LATE,DOM

ABSENT=object()
UK="uk-l40s-hourly-new"
US="us-l40s-hourly-new"

def scoped(facts=None,*,scope=ABSENT,offer="promo",**kwargs):
    r=row(facts,offer=offer,**kwargs)
    if scope is not ABSENT: r["scope"]=scope
    return r

def complement(scope=ABSENT,*,eligible_scope=ABSENT,offer="promo",other_offer=None,
               eligible_url="https://demo.example/us-eligible",price_url="https://demo.example/uk-offer",
               price_note="UK-only reviewed offer and billing evidence",eligible_note="US-only reviewed eligibility evidence",
               data_use="normal"):
    f=dict(FACT); f.pop("eligibility"); f["data_use"]=data_use
    return (scoped(f,scope=scope,offer=offer,url=price_url,note=price_note),
            scoped({"eligibility":"eligible"},scope=eligible_scope,offer=other_offer or offer,
                   url=eligible_url,note=eligible_note))

class ScopeTests(unittest.TestCase):
    def assert_both(self, pair, expected):
        for rr in (pair,pair[::-1]):
            results=audit(*rr)
            self.assertEqual([(r.get("scope"),r["status"]) for r in results],expected)

    def test_cross_market_unscoped_complement_held_both_orders(self):
        p=complement()
        self.assert_both(p,[(None,"NEEDS_EVIDENCE")])
        r=audit(*p)[0]
        self.assertIn("scope",r["missing_fields"])
        self.assertEqual(r["facts"],{}); self.assertEqual(r["proof_by_field"],{})
        self.assertFalse(r["expiry_known"]); self.assertEqual(len(r["unscoped_observations"]),2)
        individual={v["source"]["url"]:v["facts"] for v in r["unscoped_observations"]}
        self.assertNotIn("eligibility",individual["https://demo.example/uk-offer"])
        self.assertEqual(individual["https://demo.example/us-eligible"],{"eligibility":"eligible"})

    def test_cross_market_explicit_scope_both_orders(self):
        p=complement(UK,eligible_scope=US)
        self.assert_both(p,[(UK,"NEEDS_EVIDENCE"),(US,"NEEDS_EVIDENCE")])
        r=audit(*p)
        self.assertEqual(r[0]["missing_fields"],["eligibility"])
        self.assertNotIn("eligibility",r[0]["proof_by_field"])
        self.assertNotIn("cost_usd",r[1]["proof_by_field"])
        self.assertTrue(all(len(x["sources"])==1 for x in r))

    def test_distinct_scope_qualified_offer_slug_existing(self):
        p=complement(offer="promo-uk",other_offer="promo-us")
        for rr in (p,p[::-1]):
            self.assertEqual([(r["offer"],r["status"]) for r in audit(*rr)],
                             [("promo-uk","NEEDS_EVIDENCE"),("promo-us","NEEDS_EVIDENCE")])

    def test_distinct_scope_same_canonical_url_no_cross_replace(self):
        same="https://demo.example/terms"
        p=complement(UK,eligible_scope=US,price_url=same,eligible_url=same)
        self.assert_both(p,[(UK,"NEEDS_EVIDENCE"),(US,"NEEDS_EVIDENCE")])

    def test_same_explicit_scope_complement_still_qualifies(self):
        p=complement(UK,eligible_scope=UK,eligible_url="https://demo.example/uk-eligible",
                     eligible_note="UK-only reviewed eligibility")
        self.assert_both(p,[(UK,"FREE_CANDIDATE")])
        r=audit(*p)[0];self.assertEqual(len(r["sources"]),2)
        self.assertEqual(r["proof_by_field"]["eligibility"][0]["source"],"https://demo.example/uk-eligible")
        self.assertEqual(r["proof_by_field"]["cost_usd"][0]["source"],"https://demo.example/uk-offer")

    def test_legacy_single_full_unscoped_and_compatible_observation(self):
        full=row()
        confirming=row({"requires_card":False},url="https://demo.example/terms")
        self.assertEqual(audit(full)[0]["status"],"FREE_CANDIDATE")
        self.assertNotIn("scope",audit(full)[0])
        self.assert_both((full,confirming),[(None,"FREE_CANDIDATE")])

    def test_unscoped_legacy_training_complement_is_not_candidate(self):
        p=complement(data_use="training")
        self.assert_both(p,[(None,"NEEDS_EVIDENCE")])
        p=complement(UK,eligible_scope=UK,eligible_note="UK-only eligibility",data_use="training")
        self.assert_both(p,[(UK,"REVIEW_DATA_USE")])

    def test_unknown_scope_does_not_join_explicit(self):
        p=complement(UK,eligible_scope=None)
        for rr in (p,p[::-1]):
            results=audit(*rr)
            self.assertEqual(len(results),2)
            self.assertEqual({r.get("scope"):r["status"] for r in results},{None:"NEEDS_EVIDENCE",UK:"NEEDS_EVIDENCE"})
        p=complement(None,eligible_scope=None)
        self.assert_both(p,[(None,"NEEDS_EVIDENCE")])

    def test_invalid_unknown_scope_and_nested_scope_fields(self):
        for x in ("unknown","unspecified","mixed","",False,["uk"],{"country":"uk"},"UK","uk/sku","x"*81):
            with self.subTest(x=x),self.assertRaises(oe.EvidenceError):
                audit(scoped(scope=x))
        for field in ("scope","market"):
            r=row();r["source"][field]=UK
            with self.assertRaises(oe.EvidenceError):audit(r)
            r=row();r["facts"][field]=UK
            with self.assertRaises(oe.EvidenceError):audit(r)

    def test_scope_prefix_and_hierarchy_never_inferred(self):
        p=complement("us-l40s",eligible_scope="us-l40s-hourly")
        self.assert_both(p,[("us-l40s","NEEDS_EVIDENCE"),("us-l40s-hourly","NEEDS_EVIDENCE")])

    def test_same_scope_conflicting_tied_observations_and_duplicate(self):
        one=scoped(scope=UK)
        two=scoped({**FACT,"requires_card":True},scope=UK)
        for rr in ((one,two),(two,one),(one,two,one)):
            r=audit(*rr)[0]
            self.assertEqual(r["status"],"CONFLICT")
            self.assertEqual({x["value"] for x in r["conflicts"]["requires_card"]},{True,False})
            self.assertEqual(len(r["sources"]),2)
        revised=scoped({"eligibility":"unknown"},scope=UK,observed=T)
        self.assertEqual(audit(one,revised)[0]["status"],"NEEDS_EVIDENCE")
        self.assertEqual(len(audit(one,one)[0]["sources"]),1)

    def test_reviewed_exact_host_and_source_class_still_required(self):
        good=scoped({k:v for k,v in FACT.items() if k!="eligibility"},scope=UK)
        for other in (scoped({"eligibility":"eligible"},scope=UK,url="https://other.example/x"),
                      scoped({"eligibility":"eligible"},scope=UK,url="https://demo.example/x",note=None),
                      scoped({"eligibility":"eligible"},scope=UK,url="https://demo.example/x",kind="discovery")):
            r=audit(good,other)[0]
            self.assertEqual(r["status"],"NEEDS_EVIDENCE")
            self.assertNotIn("eligibility",r["proof_by_field"])

    def test_scope_timing_and_user_seen_no_cross_scope_leak(self):
        one=scoped(scope=UK); two=scoped(scope=US)
        seen={("demo","promo",UK):oe.parse_time(T),("demo","promo"):oe.parse_time(T)}
        results={r["scope"]:r for r in audit(one,two,seen=seen)}
        self.assertEqual(results[UK]["timing"]["lead_seconds"],86400)
        self.assertIsNone(results[US]["timing"]["lead_seconds"])

    def test_cli_scoped_user_seen_and_json_text_identity(self):
        p=complement(UK,eligible_scope=US)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            D=Path(tmp); records=D/"rows.jsonl"; domains=D/"domains.json"; seen=D/"seen.jsonl"
            records.write_text("\n".join(json.dumps(x) for x in p)+"\n",encoding="utf8")
            domains.write_text(json.dumps(DOM),encoding="utf8")
            seen.write_text(json.dumps({"provider":"demo","offer":"promo","scope":UK,"first_observed":T})+"\n",encoding="utf8")
            args=["audit","--records",str(records),"--domains",str(domains),"--as-of",T,"--user-seen",str(seen)]
            with contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()) as err:
                code=oe.main(args+["--format","json"])
            self.assertEqual(code,0,err.getvalue())
            rows=json.loads(out.getvalue());self.assertEqual([r["scope"] for r in rows],[UK,US])
            self.assertEqual(rows[0]["timing"]["lead_seconds"],86400);self.assertIsNone(rows[1]["timing"]["lead_seconds"])
            with contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()) as err:
                code=oe.main(args)
            self.assertEqual(code,0,err.getvalue())
            self.assertIn("demo/promo ["+UK+"]",out.getvalue())
            self.assertIn("demo/promo ["+US+"]",out.getvalue())

if __name__=="__main__":unittest.main()
