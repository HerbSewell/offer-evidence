# OfferEvidence

**Evidence-first discovery and review of public developer offers.** A small, offline-first Python CLI that helps researchers distinguish genuinely useful free offers from promotional claims, ambiguous credit units, expired offers, and costly/training conditions. It does not sign anyone up, spend credits, retrieve personal records, or automate purchases.

A search result is a lead, not an offer. A provider's announcement may be accurate but incomplete; separate terms may conflict with it. A documented first observation is different from a publication date, and neither proves that a person was notified. OfferEvidence makes those distinctions visible rather than collapsing them into a misleading "free" flag.

## Quick start

Python 3.10+; standard library only. No install, credentials, or network required.
CLI stdout is UTF-8 (including redirected output on legacy-codepage systems).

```sh
git clone https://github.com/HerbSewell/offer-evidence.git
cd offer-evidence
python -B offerevidence.py audit --records examples/synthetic.jsonl --domains examples/domains.json --as-of 2026-12-24T14:12:00Z --user-seen examples/user-seen.jsonl
python -B -m unittest discover -s tests -v
```

The fictional fixture demonstrates these distinct results:

| Status | Meaning |
| --- | --- |
| `FREE_CANDIDATE` | Curated evidence records an eligible, active-at-observation, no-card/no-renewal/no-overage offer, with relevant data-use and claim-window terms present. Review live availability before claiming. |
| `REVIEW_DATA_USE` | Otherwise qualified, but terms permit training use: review whether the intended inputs are appropriate. |
| `NEEDS_EVIDENCE` | Material terms, eligibility, observation, or dated claim-window details remain unknown. |
| `CONFLICT` | Current reviewed primary sources disagree; do not choose one silently. |
| `UNVERIFIED` | Discovery-only or no reviewed note from a configured exact primary host. |
| `NOT_STARTED` / `EXPIRED` / `UNAVAILABLE` | The recorded time bounds or observation say not available for claim. |
| `INELIGIBLE` / `COST_OR_OBLIGATION` | Known missing eligibility or price/card/renewal/overage condition. |

The classifications summarize the recorded evidence **as of the cutoff**, not real-time verification; source truth, timing precision, and individual account eligibility still require independent human review. A candidate can be stale.

Add `--format json` for structured facts, missing fields, conflicts, each field's reviewed source URL and observation time, and first-recorded discovery timing. The included public metadata example is a deliberately incomplete review of Exa's public program/pricing and privacy documentation, not a record of any applicant, credit grant, account balance, or charged usage:

```sh
python -B offerevidence.py audit --records examples/public-metadata.jsonl --domains examples/domains.json --as-of 2026-12-24T14:12:00Z --format json
```

## Evidence format

Each JSONL line is one curator's dated observation. Example (fictional):

```json
{"provider":"example","offer":"winter-grant","source":{"url":"https://example.com/winter","kind":"primary","observer":"reviewer","observed_at":"2026-12-23T14:10:00Z","published_at":"2026-12-23T14:00:00Z","review_note":"Fictional demonstration; actual sources must be reviewed independently."},"facts":{"benefit":"100 synthetic public-document tasks","cost_usd":0,"requires_card":false,"auto_renew":false,"overage_possible":false,"eligibility":"unknown","data_use":"normal","active_at_observation":true,"claim_window":"dated","starts_at":"2026-12-23T14:00:00Z","ends_at":"2026-12-30T00:00:00Z"}}
```

- Use a stable provider and **separate offer key**; one pricing page may describe several offers. When multiple reviewed sources supply complementary facts, set the same explicit top-level `scope` key only after independently establishing that every source applies to the same market, product/SKU, tier, billing period and relevant eligibility class. For example, `"scope":"us-l40s-hourly-new"` and `"scope":"uk-l40s-hourly-new"` are separate evidence groups even with the same offer key. Use a stable lowercase safe slug (up to 80 characters); do not include account identifiers or personal details. Scope keys are exact, not geographic hierarchy, wildcard, or proof of individual eligibility. Do not infer scope from review notes or from a shared URL. Missing/null scope means unknown; `unknown`, `unspecified` and `mixed` are not verified scope keys. Legacy unscoped observations still establish the terms supported by a single current reviewed source, including legitimate partial or disqualifying observations. When no such source supports every assembled known term, the unscoped composite is held as `NEEDS_EVIDENCE` with `scope` and any already-missing fields in `missing_fields`; it cannot assert a compound free, partial, expired or ineligible offer. Direct conflicting claims remain `CONFLICT`. A compound timeline conflict needs common applicability or an actually inconsistent individual observation. In any such unscoped composite result, `facts` and `proof_by_field` are empty and expiry is unestablished; individually sourced current claims appear as `unscoped_observations` for review, not as an assembled offer. This can withhold an unscoped negative at the offer level; individual negative claims are retained and can be qualified by establishing their applicability.
- `source.kind`: `primary` or `discovery`. Primary records need a short truthful `review_note` describing the actual supporting public evidence and an exact reviewed host listed in the domain configuration. Example.com above is illustrative, not automatically trusted. URL host alone does not prove authorship or truth, and a curated note is not machine validation. Prefer brief paraphrases and direct public links, not copied source pages.
- `observer`: `scout`, `user`, or `reviewer`. A scout observation can be an unconfirmed lead, not a verified or delivered alert.
- Times use timezone-aware ISO 8601 with seconds. Include `published_at` only if actually supported; do not manufacture a timestamp from a date-only label. A later observation cannot establish that a search engine indexed a page earlier. Audit ignores observations after the cutoff.
- `active_at_observation` is an actual evidence assertion that the **claim window** was open, not account activation. `claim_window` is `dated`, `ongoing` (provider describes a continuing offer, no stated closing date), or `unknown`. `ends_at` is the claim cutoff, not the separate expiration of any earned grant. A dated claim window needs an explicit cutoff. No cutoff is not an infinite entitlement.
- Costs are USD claims, not verified payments. A card-required zero-cost trial or conditional paid overage is not an unrestricted free route. Keep eligibility account-specific, conditional or unknown where appropriate. Do not invent exact conversions of token/credit/compute units.
- Within the same exact offer and scope, a source's newest observed version replaces its older assertion at the same canonical URL; same-time conflicts and disagreements across separate reviewed sources remain visible. A new partial observation can make an earlier field unknown. Add a review note for exact page sections when anchor fragments differ. Recognized tracking parameters are stripped, material offer parameters retained in order. Credential-like URLs and local/numeric hosts are refused conservatively; do not rely on filtering as comprehensive secret detection.
- Training is a material term, not necessarily forbidden. Public-domain, synthetic, or appropriately licensed data can be reviewed for a training-permitted use; private, confidential, identity, medical, financial, or credential data must never enter a public demo or search query.
- `user-seen.jsonl` optionally supplies separately recorded first observations (`provider`, `offer`, `first_observed`, optional exact `scope` for a scoped offer). An unscoped observation cannot establish timing for a scoped offer or another scope. Positive `lead_seconds` means the recorded scout found a lead first. Negative means a recorded user observation occurred first. A scope-held unscoped composite keeps its raw earliest group observation timestamps, including the recorded scout and user times, but has `lead_seconds: null`, `comparison: "unknown_not_a_miss"` and `scope_comparability: "unresolved"`. The text report marks these as group timestamps only. Do not count this as a same-market scout win, user win or miss. Missing evidence is **unknown, not a proven miss**. Neither proves coverage, timeliness of actual delivery, or service performance.

## Optional Exa public discovery

The Exa adapter is intentionally narrow: prepare a reproducible public search, or make one separately authorized HTTPS request with at most ten results. Discovery output contains URL/title/search-supplied timestamp only; raw highlights, page bodies, and provider notices are not written into records. Review original source pages independently and create separate reviewed evidence. No automatic enrollment or account changes.

```sh
# No network. Inspect the exact payload.
python -B offerevidence.py plan-exa --query "official developer credits open source sponsorship December 2026" --num-results 5
# No network. Process fictional saved response.
python -B offerevidence.py import-exa --file examples/exa-mock.json --observed-at 2026-12-24T14:12:00Z
```

Only after independently verifying your own permitted funding, privacy settings, and billing (and providing your key to a secure process environment) run:

```sh
python -B offerevidence.py search-exa --approve-one-query --query "official developer credits open source sponsorship December 2026" --num-results 5
```

The key must be supplied via `EXA_API_KEY` by an approved local secret mechanism. Never paste it in source, shells recorded into history, URLs, chat, fixtures or output. This one live command sends the public query to `https://api.exa.ai/search` over HTTPS, `type: lite`, `contents.highlights: true`; no redirects, proxy or retries, no provider fallback. `--include-domain` is optional exact host filtering; search-supplied dates are estimates, not evidence of historical index presence. `lite` is cache-limited and not historical snapshot retrieval. Rate card at the time of this public review: $0.004 per lite request, up to 10 results ([pricing](https://exa.ai/pricing), [API docs](https://exa.ai/docs/reference/search), [search quickstart](https://exa.ai/docs/search/quickstart)). The sanitized stderr receipt reports the provider-returned cost if present, flags estimates exceeding that observed rate and presence of warnings/notices, and explicitly leaves posted account debit and remaining credits unverified. **Credits are not a spending cap.** This CLI cannot know your account balance, paid entitlement, future prices, or exact eligibility. Do not run the live command without a verified permitted route; no live API was exercised by this project's tests. Exa [billing docs](https://exa.ai/docs/admin/billing) and [privacy policy](https://exa.ai/privacy-policy) are authoritative; query data may be used for model training. Only public, non-personal search terms are appropriate.

## Research workflow and direction

1. Collect search leads via public search queries or export existing public-source candidates; normalize/dedupe and record the actual observation time.
2. Independently review the specific offer page and official terms. Record the necessary facts with source notes, not promotional assertions as verification.
3. Audit the recorded as-of window. Separate a verified eligible route from conflicting, expired, or unknown possibilities.
4. Compare documented first observations against an independent baseline. Report missing evidence, not a fictional miss, and count only actually useful independently reviewed leads.
5. Future evaluation: use Exa date-bounded and domain-constrained public searches versus an independently assembled public reference set of documented provider announcements; compare unique reviewed eligible leads, timing limitations, query cost and research time. Report misses and coverage with source dates and measured outcomes. No fabricated application success, precision/recall, speed or adoption claims.

The initial implementation and its regression tests are original. It is maintained as a new open-source research utility, not a commercial service. Source code and original fictional fixtures use the [MIT license](LICENSE); external source pages remain subject to their respective terms. No private project, personal record, customer transcript, paid inference, or real API key is included. No sponsor support or funding is currently claimed.

Contributions with small reproducible synthetic cases, source-linked evidence, or separately consented public data are welcome. Do not submit personal data or provider credentials.
