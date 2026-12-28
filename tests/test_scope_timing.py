"""Scope-held observation timelines are not verified same-market lead times."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from test_offerevidence import oe,row,audit,FACT,DOM,T,EARLY,LATE
from test_scope import scoped,UK,US

def rows(when_scout=EARLY,when_user=T,*,user_observer="user",scope=None):
    terms={k:v for k,v in FACT.items() if k!="eligibility"}
    a=row(terms,url="https://demo.example/uk",observed=when_scout,observer="scout",note="UK-only reviewed pricing")
    b=row({"eligibility":"eligible"},url="https://demo.example/us",observed=when_user,observer=user_observer,note="US-only reviewed eligibility")
    if scope is not None:
        a["scope"]=scope;b["scope"]=scope
        b["source"]["url"]="https://demo.example/uk-eligible"
        b["source"]["review_note"]="UK-only reviewed eligibility"
    return a,b

class ScopeTimingTests(unittest.TestCase):
    def assert_unknown(self,r,first_s,first_u):
        t=r["timing"]
        self.assertIsNone(t["lead_seconds"])
        self.assertEqual(t["comparison"],"unknown_not_a_miss")
        self.assertEqual(t["scope_comparability"],"unresolved")
        self.assertEqual(t["first_scout_observed"],first_s)
        self.assertEqual(t["first_user_observed"],first_u)
        self.assertEqual(len(r["unscoped_observations"]),2)

    def test_unscoped_cross_market_positive_lead_both_orderings(self):
        # Exact independently executed minimal probe (original script was stdin).
        a=row({"cost_usd":0},url="https://demo.example/uk-t",observed=EARLY,observer="scout",note="UK only")
        b=row({"eligibility":"eligible"},url="https://demo.example/us-t",observed=T,observer="user",note="US only")
        for p in ((a,b), rows()):
            for rr in (p,p[::-1]):
                r=audit(*rr)[0]
                self.assertEqual(r["status"],"NEEDS_EVIDENCE")
                self.assertIn("scope",r["missing_fields"])
                self.assert_unknown(r,EARLY,T)
                self.assertEqual({s["url"]:s["observed_at"] for s in r["sources"]},
                                 {x["source"]["url"]:x["source"]["observed_at"] for x in p})

    def test_unscoped_cross_market_negative_and_tied_lead_both_orderings(self):
        for when_s,when_u in ((T,EARLY),(EARLY,EARLY)):
            p=rows(when_s,when_u)
            for rr in (p,p[::-1]):
                r=audit(*rr)[0]
                self.assert_unknown(r,when_s,when_u)

    def test_unscoped_external_user_seen_not_a_win(self):
        p=rows(user_observer="reviewer")
        for seen_time,expected in ((T,T),(LATE,None)):
            seen={("demo","promo"):oe.parse_time(seen_time)}
            r=audit(*p,seen=seen)[0]
            self.assert_unknown(r,EARLY,expected)
            self.assertEqual(r["timing"]["first_recorded_observation"],EARLY)

    def test_explicit_same_scope_complement_qualified_timing(self):
        for when_s,when_u,lead,direction in ((EARLY,T,86400,"scout_before_user"),(T,EARLY,-86400,"scout_after_user"),(T,T,0,"same_time")):
            p=rows(when_s,when_u,scope=UK)
            for rr in (p,p[::-1]):
                r=audit(*rr)[0]
                self.assertEqual(r["status"],"FREE_CANDIDATE")
                t=r["timing"];self.assertEqual(t["lead_seconds"],lead)
                self.assertEqual(t["comparison"],direction)
                self.assertNotIn("scope_comparability",t)

    def test_distinct_verified_scopes_never_mix_timing(self):
        a=scoped(scope=UK,observer="scout",observed=EARLY)
        b=scoped(scope=US,observer="user",observed=T)
        r={x["scope"]:x for x in audit(a,b)}
        self.assertEqual(set(r),{UK,US})
        for x in r.values():
            self.assertIsNone(x["timing"]["lead_seconds"])
            self.assertEqual(x["timing"]["comparison"],"unknown_not_a_miss")
            self.assertNotIn("scope_comparability",x["timing"])
        self.assertEqual(r[UK]["timing"]["first_scout_observed"],EARLY)
        self.assertIsNone(r[UK]["timing"]["first_user_observed"])
        self.assertEqual(r[US]["timing"]["first_user_observed"],T)
        self.assertIsNone(r[US]["timing"]["first_scout_observed"])

    def test_single_source_legacy_record_and_same_url_current_timing(self):
        a=row(observer="scout",observed=EARLY)
        seen={("demo","promo"):oe.parse_time(T)}
        b=row(observer="user",observed=T)
        for r in (audit(a,seen=seen)[0],audit(a,b)[0]):
            self.assertEqual(r["status"],"FREE_CANDIDATE")
            self.assertEqual(r["timing"]["lead_seconds"],86400)
            self.assertEqual(r["timing"]["comparison"],"scout_before_user")
            self.assertNotIn("scope_comparability",r["timing"])

    def test_cli_raw_group_timestamps_explicitly_qualified(self):
        p=rows()
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            D=Path(tmp);records=D/"rows.jsonl";domains=D/"domains.json"
            records.write_text("\n".join(json.dumps(x) for x in p)+"\n",encoding="utf8")
            domains.write_text(json.dumps(DOM),encoding="utf8")
            args=["audit","--records",str(records),"--domains",str(domains),"--as-of",T]
            with contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()) as err:
                code=oe.main(args+["--format","json"])
            self.assertEqual(code,0,err.getvalue())
            r=json.loads(out.getvalue())[0];self.assert_unknown(r,EARLY,T)
            with contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()) as err:
                code=oe.main(args)
            self.assertEqual(code,0,err.getvalue())
            self.assertIn("first-scout="+EARLY,out.getvalue())
            self.assertIn("scope-timing=unresolved",out.getvalue())
            self.assertIn("group timestamps only",out.getvalue())

if __name__=="__main__":unittest.main()
