"""Independent v2 regressions for every unscoped composite disposition."""
import unittest
from test_offerevidence import oe,row,audit,FACT,T,EARLY,LATE
from test_scope import scoped,UK,US

def partial_without(*fields):
    return {k:v for k,v in FACT.items() if k not in fields}

class UnscopedUnionTests(unittest.TestCase):
    def assert_hold(self, rows, missing, *, status="NEEDS_EVIDENCE", conflict_fields=()):
        for order in (rows,rows[::-1]):
            r=audit(*order)[0]
            self.assertEqual(r["status"],status)
            self.assertEqual(r["missing_fields"],missing)
            self.assertEqual(r["facts"],{})
            self.assertEqual(r["proof_by_field"],{})
            self.assertFalse(r["expiry_known"])
            self.assertEqual(set(r["conflicts"]),set(conflict_fields))
            source_claims=[{"source":oe.normalize_record(x)["source"],"facts":oe.normalize_record(x)["facts"]} for x in order]
            self.assertCountEqual(r["unscoped_observations"],source_claims)

    def test_missing_data_use_still_no_union_both_orders(self):
        # Exact two-source counterexample: UK-only billing terms except eligibility/data use,
        # and US-only eligibility. NEEDS status alone did not stop composite fact exposure.
        rows=(row(partial_without("eligibility","data_use"),url="https://demo.example/uk-offer",note="UK-only reviewed billing terms"),
              row({"eligibility":"eligible"},url="https://demo.example/us-eligible",note="US-only reviewed eligibility"))
        self.assert_hold(rows,["data_use","scope"])

    def test_ineligible_other_market_not_projected_both_orders(self):
        rows=(row(partial_without("eligibility"),url="https://demo.example/uk-offer",note="UK-only reviewed billing terms"),
              row({"eligibility":"ineligible"},url="https://demo.example/us-eligible",note="US-only reviewed eligibility"))
        self.assert_hold(rows,["scope"])

    def test_single_source_negative_preserved(self):
        for facts,expected in (
            ({"eligibility":"ineligible"},"INELIGIBLE"),
            ({**FACT,"eligibility":"ineligible"},"INELIGIBLE"),
            ({"requires_card":True},"COST_OR_OBLIGATION"),
            ({"overage_possible":True},"COST_OR_OBLIGATION"),
            ({"cost_usd":12},"COST_OR_OBLIGATION"),
            ({"auto_renew":True},"COST_OR_OBLIGATION"),
            ({"active_at_observation":False},"UNAVAILABLE"),
            ({"ends_at":EARLY},"EXPIRED"),
            ({"starts_at":LATE},"NOT_STARTED"),
            ({"benefit":"Only a partial claim"},"NEEDS_EVIDENCE")):
            with self.subTest(facts=facts):
                r=audit(row(facts))[0]
                self.assertEqual(r["status"],expected)
                self.assertNotIn("scope",r["missing_fields"])
                self.assertNotIn("unscoped_observations",r)
                self.assertEqual(r["facts"],oe.normalize_facts(facts))

    def test_one_current_source_superset_partial_stays_partial(self):
        a=row({"benefit":"One source","eligibility":"ineligible"})
        b=row({"benefit":"One source"},url="https://demo.example/other")
        for order in ((a,b),(b,a)):
            r=audit(*order)[0]
            self.assertEqual(r["status"],"INELIGIBLE")
            self.assertEqual(r["facts"],a["facts"])
            self.assertNotIn("scope",r["missing_fields"])
            self.assertNotIn("unscoped_observations",r)

    def test_mixed_cost_and_timeline_and_availability_never_combine(self):
        f=partial_without("eligibility","requires_card","active_at_observation","starts_at","ends_at")
        # No other source establishes applicability of hard negative.
        for extra in ({"requires_card":True},{"eligibility":"ineligible"},{"active_at_observation":False},
                      {"ends_at":EARLY},{"starts_at":LATE},{"cost_usd":0,"overage_possible":True}):
            g=dict(f)
            # Remove overlapping values so this is scope ambiguity, not direct field conflict.
            for field in extra:g.pop(field,None)
            a=row(g,url="https://demo.example/uk-offer")
            b=row(extra,url="https://demo.example/us-other")
            known={**g,**extra}
            expected=[x for x in oe.REQUIRED_FIELDS if x not in known]
            if known.get("claim_window")=="dated" and "ends_at" not in known:expected.append("ends_at")
            self.assert_hold((a,b),expected+["scope"])

    def test_explicit_same_scope_partial_negative_and_timing_valid(self):
        a=scoped(partial_without("eligibility"),scope=UK,url="https://demo.example/uk-offer")
        b=scoped({"eligibility":"ineligible"},scope=UK,url="https://demo.example/uk-eligible")
        for order in ((a,b),(b,a)):
            r=audit(*order)[0]
            self.assertEqual(r["status"],"INELIGIBLE")
            self.assertEqual(r["scope"],UK)
            self.assertEqual(r["facts"]["eligibility"],"ineligible")
            self.assertTrue(r["expiry_known"])
            self.assertNotIn("unscoped_observations",r)

    def test_direct_conflict_retained_even_if_other_terms_mixed(self):
        rows=(row({"requires_card":True},url="https://demo.example/card-a"),
              row({"requires_card":False},url="https://demo.example/card-b"),
              row({"benefit":"A benefit"},url="https://demo.example/benefit"),
              row({"eligibility":"ineligible"},url="https://demo.example/eligibility"))
        expected=[x for x in oe.REQUIRED_FIELDS if x not in {"benefit","eligibility"}]+["scope"]
        self.assert_hold(rows,expected,status="CONFLICT",conflict_fields=("requires_card",))
        r=audit(*rows)[0]
        self.assertEqual({x["value"] for x in r["conflicts"]["requires_card"]},{False,True})

    def test_compound_temporal_conflict_requires_common_scope(self):
        a=row({"claim_window":"ongoing"},url="https://demo.example/offer")
        b=row({"ends_at":LATE},url="https://demo.example/other")
        self.assert_hold((a,b),[x for x in oe.REQUIRED_FIELDS if x!="claim_window"]+["scope"])
        aa=scoped({"claim_window":"ongoing"},scope=UK,url="https://demo.example/offer")
        bb=scoped({"ends_at":LATE},scope=UK,url="https://demo.example/other")
        r=audit(aa,bb)[0]
        self.assertEqual(r["status"],"CONFLICT")
        self.assertIn("claim_window",r["conflicts"])
        self.assertNotIn("unscoped_observations",r)

    def test_single_current_source_semantic_conflict_not_hidden(self):
        a=row({"claim_window":"ongoing","ends_at":LATE},url="https://demo.example/offer")
        self.assertEqual(audit(a)[0]["status"],"CONFLICT")
        b=row({"benefit":"Other scope"},url="https://demo.example/other")
        self.assert_hold((a,b),[x for x in oe.REQUIRED_FIELDS if x not in {"claim_window","benefit"}]+["scope"],
                         status="CONFLICT",conflict_fields=("claim_window",))

    def test_cross_source_incompatible_start_end_held_not_compound_conflict(self):
        # Neither row is internally contradictory. Without a common applicability
        # key the two dates are not one proven offer's start/end pair.
        a=row({"starts_at":LATE},url="https://demo.example/offer")
        b=row({"ends_at":EARLY},url="https://demo.example/other")
        self.assert_hold((a,b),list(oe.REQUIRED_FIELDS)+["scope"])
        with self.assertRaises(oe.EvidenceError):
            audit(row({"starts_at":LATE,"ends_at":EARLY}))

    def test_replaced_full_row_not_a_current_scope_proof(self):
        full=row()
        newer=row({"cost_usd":0},observed=T)
        other=row({"eligibility":"ineligible"},url="https://demo.example/other")
        for order in ((full,newer,other),(other,newer,full)):
            r=audit(*order)[0]
            self.assertEqual(r["status"],"NEEDS_EVIDENCE")
            self.assertIn("scope",r["missing_fields"])
            self.assertEqual(r["facts"],{})
            obs=r["unscoped_observations"]
            self.assertEqual(len(obs),2)
            self.assertEqual({x["source"]["url"]:x["facts"] for x in obs},
                             {newer["source"]["url"]:{"cost_usd":0.0},other["source"]["url"]:{"eligibility":"ineligible"}})

if __name__=="__main__":unittest.main()
