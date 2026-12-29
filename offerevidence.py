#!/usr/bin/env python3
"""OfferEvidence: evidence-first auditing and discovery of public developer offers.

The offline audit performs no network requests and does not change accounts.
An explicit, separately opted-in Exa search adapter makes one capped public
search request. It sends only the caller-approved public query to Exa;
it does not perform enrollment, purchases, or supply account credentials to other sites.
"""
from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import unicodedata
from typing import Any, Iterable

EXA_SEARCH = "https://api.exa.ai/search"
MAX_SEARCH_BYTES = 1_000_000
TRACKING_KEYS = {"gclid", "fbclid", "msclkid"}
SECRET_QUERY_KEYS = {
    "api_key", "apikey", "access_token", "refresh_token", "auth_token",
    "token", "password", "passwd", "secret", "client_secret", "signature",
    "session", "sessionid", "session_id", "cookie", "authorization", "x_api_key",
    "credential", "credentials", "auth", "code", "sig", "accesskey", "key",
    "x_amz_credential", "x_amz_signature", "x_amz_security_token",
}
SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
FACT_FIELDS = (
    "benefit", "cost_usd", "requires_card", "auto_renew",
    "overage_possible", "eligibility", "data_use", "active_at_observation",
    "claim_window", "starts_at", "ends_at",
)
REQUIRED_FIELDS = (
    "benefit", "cost_usd", "requires_card", "auto_renew",
    "overage_possible", "eligibility", "data_use", "active_at_observation", "claim_window",
)
ORDER = {
    "FREE_CANDIDATE": 0, "REVIEW_DATA_USE": 1,
    "NEEDS_EVIDENCE": 2, "CONFLICT": 3, "UNVERIFIED": 4,
    "NOT_STARTED": 5, "EXPIRED": 6, "INELIGIBLE": 7,
    "UNAVAILABLE": 8, "COST_OR_OBLIGATION": 9,
}

class EvidenceError(ValueError):
    """A sanitized input/evidence failure; details never include credentials."""

def parse_time(value: str) -> dt.datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise EvidenceError("timestamp must be an explicit timezone-aware ISO 8601 string")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        raise EvidenceError("invalid timezone-aware ISO 8601 timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise EvidenceError("timestamp must include timezone")
    # Dates alone do not imply midnight at the provider's boundary.
    if not re.search(r"[Tt ]\d{2}:\d{2}:\d{2}", value):
        raise EvidenceError("timestamp must include seconds and timezone")
    try:
        return parsed.astimezone(dt.timezone.utc)
    except (OverflowError, ValueError):
        raise EvidenceError("timestamp outside supported date range") from None

def iso(x: dt.datetime) -> str:
    return x.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")

def clean_slug(value: Any) -> str:
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise EvidenceError("provider and offer keys must be lowercase safe slugs")
    return value

def clean_scope(value: Any) -> str | None:
    """A curator's explicit, exact applicability key; absent means unknown."""
    if value is None:
        return None
    if not isinstance(value, str) or not SLUG.fullmatch(value) or value in {"unknown", "unspecified", "mixed"}:
        raise EvidenceError("scope must be an explicit safe slug or absent")
    return value

def canonical_url(raw: Any) -> str:
    """Normalize public HTTPS evidence URLs without dropping offer-specific query keys.

    This function doesn't certify that a domain is trustworthy or fetch anything.
    Reject private/local literal hosts and likely secret-bearing URLs.
    """
    if not isinstance(raw, str) or not (1 <= len(raw) <= 2048):
        raise EvidenceError("invalid URL")
    if any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in raw):
        raise EvidenceError("invalid URL")
    try:
        p = urllib.parse.urlsplit(raw)
        if p.scheme.lower() != "https" or p.username is not None or p.password is not None or not p.hostname:
            raise EvidenceError("only HTTPS evidence URLs without embedded credentials are accepted")
        host = p.hostname.lower().rstrip(".").encode("idna").decode("ascii")
        if host == "localhost" or host.endswith((".local", ".internal", ".localhost")) or "." not in host:
            raise EvidenceError("local/private evidence hosts are not accepted")
        if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")):
            raise EvidenceError("invalid public hostname")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if re.fullmatch(r"[0-9.]+", host):
                raise EvidenceError("literal or ambiguous numeric evidence hosts are not accepted") from None
        else:
            raise EvidenceError("literal IP evidence hosts are not accepted")
        if host.split(".")[-1].isdigit():
            raise EvidenceError("ambiguous numeric host rejected")
        path_decoded = urllib.parse.unquote(p.path).lower()
        if re.search(r"/(?:sessions?|tokens?|credentials?|passwords?|secrets?)(?:/|$)", path_decoded):
            raise EvidenceError("possible private credential/session path rejected")
        if any(ord(c) < 32 or ord(c) == 127 for c in path_decoded):
            raise EvidenceError("invalid URL path")
        if p.port not in (None, 443):
            raise EvidenceError("nonstandard HTTPS ports are not accepted")
        pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=True, max_num_fields=50)
        kept: list[tuple[str, str]] = []
        for k, v in pairs:
            q = k.lower().replace("-", "_")
            if q in SECRET_QUERY_KEYS or q.startswith(("x_amz_", "x_goog_")):
                raise EvidenceError("possible credential-bearing query parameter rejected")
            if q.startswith("utm_") or q in TRACKING_KEYS:
                continue
            kept.append((k, v))
        # Keep parameter order and repetition, because referral/offer parameters can affect terms.
        return urllib.parse.urlunsplit(("https", host, p.path or "/", urllib.parse.urlencode(kept), ""))
    except EvidenceError:
        raise
    except (ValueError, UnicodeError):
        raise EvidenceError("invalid URL") from None

def bounded_text(x: Any, limit: int, label: str) -> str:
    if not isinstance(x, str) or not 1 <= len(x) <= limit:
        raise EvidenceError("invalid " + label)
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs") and c != "\t" for c in x):
        raise EvidenceError("invalid " + label)
    return x

def normalize_facts(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or any(k not in FACT_FIELDS for k in raw):
        raise EvidenceError("unexpected claim field")
    result: dict[str, Any] = {}
    for field in FACT_FIELDS:
        x = raw.get(field)
        if x is None:
            continue
        if field == "benefit":
            result[field] = bounded_text(x, 400, field)
        elif field == "cost_usd":
            if type(x) not in (int, float) or not 0 <= x <= 1e12 or not math.isfinite(x):
                raise EvidenceError("cost_usd must be a nonnegative finite number no greater than 1e12")
            result[field] = float(x)
        elif field in ("requires_card", "auto_renew", "overage_possible", "active_at_observation"):
            if type(x) is not bool:
                raise EvidenceError("billing flags must be true, false, or absent")
            result[field] = x
        elif field == "eligibility":
            if x not in ("eligible", "ineligible", "unknown"):
                raise EvidenceError("invalid eligibility")
            result[field] = x
        elif field == "claim_window":
            if x not in ("dated", "ongoing", "unknown"):
                raise EvidenceError("invalid claim_window")
            result[field] = x
        elif field == "data_use":
            if x not in ("normal", "training", "unknown"):
                raise EvidenceError("invalid data_use")
            result[field] = x
        else:
            result[field] = iso(parse_time(x))
    if "starts_at" in result and "ends_at" in result:
        if parse_time(result["ends_at"]) <= parse_time(result["starts_at"]):
            raise EvidenceError("end time must be after start time")
    return result

def normalize_record(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - {"provider", "offer", "scope", "source", "facts"}:
        raise EvidenceError("invalid evidence record shape")
    scope = clean_scope(raw.get("scope"))
    s = raw.get("source")
    if not isinstance(s, dict) or set(s) - {"url", "kind", "observed_at", "published_at", "observer", "review_note"}:
        raise EvidenceError("invalid source shape")
    if s.get("kind") not in ("primary", "discovery") or s.get("observer") not in ("scout", "user", "reviewer"):
        raise EvidenceError("invalid source kind or observer")
    obs = parse_time(s.get("observed_at"))
    published = parse_time(s["published_at"]) if s.get("published_at") is not None else None
    if published and published > obs:
        raise EvidenceError("publication timestamp cannot be later than actual observation")
    return {
        "provider": clean_slug(raw.get("provider")),
        "offer": clean_slug(raw.get("offer")),
        **({"scope": scope} if scope is not None else {}),
        "source": {
            "url": canonical_url(s.get("url")), "kind": s["kind"],
            "observer": s["observer"], "observed_at": iso(obs),
            "published_at": iso(published) if published else None,
            "review_note": bounded_text(s["review_note"], 400, "review note") if s.get("review_note") is not None else None,
        },
        "facts": normalize_facts(raw.get("facts", {})),
    }

def domains_config(raw: Any) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        raise EvidenceError("domains must map provider slug to explicitly reviewed hosts")
    out = {}
    for key, hosts in raw.items():
        name = clean_slug(key)
        if not isinstance(hosts, list) or not hosts or len(hosts) > 20:
            raise EvidenceError("domains must contain nonempty host arrays")
        norm = []
        for host in hosts:
            host = bounded_text(host, 200, "host").lower().rstrip(".")
            if not re.fullmatch(r"[a-z0-9.-]+", host) or "." not in host:
                raise EvidenceError("invalid reviewed host")
            # Exact host matching avoids suffix confusion and unsafe broad domain trust.
            if urllib.parse.urlsplit(canonical_url("https://" + host)).hostname != host:
                raise EvidenceError("invalid reviewed host")
            norm.append(host)
        out[name] = sorted(set(norm))
    return out

def source_class(row: dict, domains: dict[str, list[str]]) -> str:
    s = row["source"]
    host = urllib.parse.urlsplit(s["url"]).hostname
    if s["kind"] == "primary" and s["review_note"] and host in domains.get(row["provider"], []):
        return "reviewed_primary_host"
    return "unverified_discovery"

def consolidate(rows: list[dict], domains: dict[str, list[str]], as_of: dt.datetime,
                user_seen: dict[tuple[str, ...], dt.datetime] | None = None) -> list[dict]:
    """As-of audit. Do not retroactively use findings first observed after the cutoff."""
    user_seen = user_seen or {}
    records = [normalize_record(r) for r in rows]
    groups: dict[tuple[str, str, str | None], list[dict]] = {}
    for row in records:
        if parse_time(row["source"]["observed_at"]) <= as_of:
            groups.setdefault((row["provider"], row["offer"], row.get("scope")), []).append(row)
    result: list[dict] = []
    for key, group in groups.items():
        # Deduplicate identical records; repeated citations do not strengthen proof.
        uniq = {json.dumps(r, sort_keys=True, separators=(",", ":")): r for r in group}
        group = sorted(uniq.values(), key=lambda r: (parse_time(r["source"]["observed_at"]), r["source"]["url"],
                                                      json.dumps(r["facts"], sort_keys=True)))
        prim = [r for r in group if source_class(r, domains) == "reviewed_primary_host"]
        # Repeated observations of the same exact source replace earlier observations.
        # At a tied timestamp, keep all alternatives. Different current primary sources
        # remain independent; conflicts are surfaced, never silently resolved.
        latest: dict[str, list[dict]] = {}
        by_url: dict[str, list[dict]] = {}
        for r in prim:
            by_url.setdefault(r["source"]["url"], []).append(r)
        for url, rs in by_url.items():
            newest = max(parse_time(r["source"]["observed_at"]) for r in rs)
            latest[url] = [r for r in rs if parse_time(r["source"]["observed_at"]) == newest]
        frozen = [r for rs in latest.values() for r in rs]
        values: dict[str, Any] = {}
        conflicts: dict[str, list[dict]] = {}
        proof: dict[str, list[dict]] = {}
        for field in FACT_FIELDS:
            rows_with = [r for r in frozen if field in r["facts"]]
            # Unknown flags are explicitly indeterminate; don't treat as positive proof.
            known = [r for r in rows_with if r["facts"][field] != "unknown"]
            unique_values = {json.dumps(r["facts"][field], sort_keys=True) for r in known}
            if len(unique_values) > 1:
                conflicts[field] = [{"value": r["facts"][field], "source": r["source"]["url"]}
                                    for r in known]
            elif len(unique_values) == 1 and len(known) == len(rows_with):
                values[field] = known[0]["facts"][field]
                proof[field] = [{"source": r["source"]["url"],
                                 "observed_at": r["source"]["observed_at"],
                                 "review_note": r["source"]["review_note"]} for r in known]
            # A newer source explicitly marked unknown should remain unknown rather than
            # overriding a conflicting independent source while silently claiming certainty.
        missing = [f for f in REQUIRED_FIELDS if f not in values]
        unscoped_observations = None
        starts = parse_time(values["starts_at"]) if "starts_at" in values else None
        ends = parse_time(values["ends_at"]) if "ends_at" in values else None
        if values.get("claim_window") == "dated" and ends is None:
            missing.append("ends_at")
        # No exact applicability key: different partial observations must not
        # become one asserted offer, even when it would be incomplete or negative.
        # A single current reviewed observation may still establish all known terms.
        scope_hold = key[2] is None and bool(values) and not any(
            all(r["facts"].get(field) == value for field, value in values.items()) for r in frozen)
        # Keep direct same-field conflicts. A compound temporal conflict requires
        # common applicability, or an actually inconsistent individual observation.
        if (values.get("claim_window") == "ongoing" and ends is not None
                and (not scope_hold or any(r["facts"].get("claim_window") == "ongoing"
                                           and "ends_at" in r["facts"] for r in frozen))):
            conflicts["claim_window"] = [{"value": "ongoing", "source": "contradicts explicit dated end"}]
        if not scope_hold and starts and ends and starts >= ends:
            conflicts["timeline"] = [{"value": {"start": iso(starts), "end": iso(ends)},
                                      "source": "incompatible primary source fields"}]
        if scope_hold:
            missing.append("scope")
            unscoped_observations = [{"source": r["source"], "facts": r["facts"]} for r in frozen]
            values, proof = {}, {}
            starts = ends = None
        if not prim:
            status = "UNVERIFIED"
        elif conflicts:
            status = "CONFLICT"
        elif scope_hold:
            status = "NEEDS_EVIDENCE"
        elif ends is not None and ends <= as_of:
            status = "EXPIRED"
        elif starts is not None and starts > as_of:
            status = "NOT_STARTED"
        elif values.get("active_at_observation") is False:
            status = "UNAVAILABLE"
        elif values.get("eligibility") == "ineligible":
            status = "INELIGIBLE"
        elif (values.get("cost_usd", 0) > 0 or any(values.get(f) is True for f in
                                                   ("requires_card", "auto_renew", "overage_possible"))):
            status = "COST_OR_OBLIGATION"
        elif missing:
            status = "NEEDS_EVIDENCE"
        elif values.get("data_use") == "training":
            status = "REVIEW_DATA_USE"
        else:
            status = "FREE_CANDIDATE"
        scout_times = [parse_time(r["source"]["observed_at"]) for r in group if r["source"]["observer"] == "scout"]
        user_times = [parse_time(r["source"]["observed_at"]) for r in group if r["source"]["observer"] == "user"]
        supplied_user = user_seen.get(key if key[2] is not None else key[:2])
        if supplied_user is not None and supplied_user <= as_of:
            user_times.append(supplied_user)
        first_s = min(scout_times) if scout_times else None
        first_u = min(user_times) if user_times else None
        timing = {
            "first_evidence_row_observed": group[0]["source"]["observed_at"],
            "first_recorded_observation": iso(min([parse_time(group[0]["source"]["observed_at"])] + user_times)),
            "first_scout_observed": iso(first_s) if first_s else None,
            "first_user_observed": iso(first_u) if first_u else None,
            # Raw group observation times remain visible. An unresolved applicability
            # union is not a verified scout-versus-user lead for the same offer.
            "lead_seconds": (first_u - first_s).total_seconds()
                            if not scope_hold and first_s is not None and first_u is not None else None,
            "comparison": ("scout_before_user" if first_s < first_u else
                           "scout_after_user" if first_s > first_u else "same_time")
                           if not scope_hold and first_s and first_u else "unknown_not_a_miss",
            **({"scope_comparability": "unresolved"} if scope_hold else {}),
        }
        result.append({
            "provider": key[0], "offer": key[1], "status": status,
            **({"scope": key[2]} if key[2] is not None else {}),
            "as_of": iso(as_of), "facts": values, "missing_fields": missing,
            "conflicts": conflicts, "proof_by_field": proof,
            **({"unscoped_observations": unscoped_observations} if unscoped_observations is not None else {}),
            "sources": [{**r["source"], "classification": source_class(r, domains)} for r in group],
            "timing": timing, "expiry_known": ends is not None,
        })
    return sorted(result, key=lambda x: (ORDER[x["status"]], x["facts"].get("ends_at", "9999"),
                                          x["provider"], x["offer"], x.get("scope", "")))

def strict_json(data: Any) -> Any:
    def pairs(items: list[tuple]) -> dict:
        out = {}
        for k, v in items:
            if k in out:
                raise EvidenceError("duplicate JSON key")
            out[k] = v
        return out
    def nonfinite(_: str):
        raise EvidenceError("non-finite JSON value")
    return json.loads(data, object_pairs_hook=pairs, parse_constant=nonfinite)

def load_jsonl(path: Path) -> list[dict]:
    result = []
    with path.open(encoding="utf-8") as handle:
        for n, line in enumerate(handle, 1):
            if not line.strip():
                continue
            if len(line) > 50_000:
                raise EvidenceError(f"record {n} too large")
            try:
                result.append(strict_json(line))
            except (ValueError, UnicodeError):
                raise EvidenceError(f"invalid JSON record at line {n}") from None
            if len(result) > 10_000:
                raise EvidenceError("record limit exceeded")
    return result

def load_user_seen(path: Path | None) -> dict[tuple[str, ...], dt.datetime]:
    out = {}
    if path is None:
        return out
    for r in load_jsonl(path):
        if (not isinstance(r, dict) or not {"provider", "offer", "first_observed"} <= set(r)
                or set(r) - {"provider", "offer", "first_observed", "scope"}):
            raise EvidenceError("invalid user observation record")
        scope = clean_scope(r.get("scope"))
        key = (clean_slug(r["provider"]), clean_slug(r["offer"])) + ((scope,) if scope is not None else ())
        value = parse_time(r["first_observed"])
        out[key] = min(out[key], value) if key in out else value
    return out

def normalize_exa_results(raw: Any, observed: dt.datetime, *, max_results: int = 10,
                          domains: list[str] | None = None, secret: str = "") -> list[dict]:
    """Import discovery-only URL/title/time results. Drop content and all raw highlights."""
    if not isinstance(raw, dict) or not isinstance(raw.get("results"), list):
        raise EvidenceError("invalid Exa search result")
    if len(raw["results"]) > max_results:
        raise EvidenceError("Exa response exceeds requested result cap")
    seen: dict[str, dict] = {}
    titles: dict[str, set[str]] = {}
    allowed = set(domains or [])
    for item in raw["results"]:
        if not isinstance(item, dict):
            continue
        try:
            url = canonical_url(item.get("url"))
        except EvidenceError:
            continue
        # Filter exact requested hosts; API ranking/domain semantics are not authority.
        if allowed and urllib.parse.urlsplit(url).hostname not in allowed:
            continue
        if secret and (secret in url or secret in str(item.get("url", ""))):
            continue
        title = item.get("title")
        title = title if isinstance(title, str) and len(title) <= 300 and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in title) else None
        if secret and title and secret in title:
            title = None
        if title is not None:
            titles.setdefault(url, set()).add(title)
        pub = item.get("publishedDate")
        try:
            pubtime = parse_time(pub)
            pubtime = pubtime if pubtime <= observed else None
        except EvidenceError:
            pubtime = None
        row = {
            "kind": "discovery_only", "url": url, "title": title,
            "observed_at": iso(observed), "search_supplied_published_at": iso(pubtime) if pubtime else None,
            "historical_index_availability": "unknown",
        }
        # Same URL may have conflicting reported publication times; mark unknown.
        if url not in seen:
            seen[url] = row
        elif seen[url]["search_supplied_published_at"] != row["search_supplied_published_at"]:
            seen[url]["search_supplied_published_at"] = None
    for u, row in seen.items():
        candidates = titles.get(u, set())
        row["title"] = next(iter(candidates)) if len(candidates) == 1 else None
    return [seen[u] for u in sorted(seen)]

def exa_payload(query: str, start: str | None, end: str | None,
                max_results: int, domains: list[str] | None = None) -> dict:
    query = bounded_text(query, 400, "public search query")
    if type(max_results) is not int or not 1 <= max_results <= 10:
        raise EvidenceError("Exa result cap is 1–10")
    payload = {"query": query, "type": "lite", "numResults": max_results,
               "contents": {"highlights": True}}
    if start:
        payload["startPublishedDate"] = iso(parse_time(start))
    if end:
        payload["endPublishedDate"] = iso(parse_time(end))
    if start and end and parse_time(start) >= parse_time(end):
        raise EvidenceError("start must precede end")
    if domains:
        if len(domains) > 10 or any(not isinstance(d, str) or not re.fullmatch(r"[a-zA-Z0-9.-]{1,200}", d) for d in domains):
            raise EvidenceError("invalid public domain list")
        payload["includeDomains"] = sorted(set(urllib.parse.urlsplit(canonical_url("https://" + d)).hostname for d in domains))
    return payload

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any):
        return None

def exa_search_once(payload: dict, key: str, *, opener: Any = None) -> Any:
    """One HTTPS request; no retry or fallback. API credits are not a spend cap."""
    if not isinstance(key, str) or not 12 <= len(key) <= 500 or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise EvidenceError("EXA_API_KEY invalid or missing")
    # Validate the supported request shape even for library callers.
    if not isinstance(payload, dict) or payload != exa_payload(payload.get("query"),
            payload.get("startPublishedDate"), payload.get("endPublishedDate"),
            payload.get("numResults"), payload.get("includeDomains")):
        raise EvidenceError("unsupported Exa request payload")
    if key in payload["query"]:
        raise EvidenceError("query contains API key; no request sent")
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    req = urllib.request.Request(
        EXA_SEARCH, data=json.dumps(payload).encode("utf-8"),
        method="POST", headers={"x-api-key": key, "Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with opener.open(req, timeout=30) as response:
            if response.geturl() != EXA_SEARCH or response.status != 200:
                raise EvidenceError("unexpected Exa destination or status; no retry")
            data = response.read(MAX_SEARCH_BYTES + 1)
            if len(data) > MAX_SEARCH_BYTES:
                raise EvidenceError("response too large; no retry")
            return strict_json(data)
    except urllib.error.HTTPError as error:
        code = error.code
        # HTTPError is also a response stream. Close it without reading the
        # provider body or letting cleanup failures expose an upstream reason.
        try:
            error.close()
        except Exception:
            raise EvidenceError(f"Exa HTTP {code} response cleanup failed — no retry") from None
        if code == 402:
            raise EvidenceError("Exa credit/budget exhausted or inaccessible (402); no retry") from None
        raise EvidenceError(f"Exa HTTP {code} — no retry") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise EvidenceError("Exa transport failure or uncertain request — reconcile before any retry") from None
    except EvidenceError:
        raise
    except (ValueError, UnicodeError):
        raise EvidenceError("Exa invalid response — no retry") from None

def cost_receipt(raw: Any) -> dict:
    """Provider-reported request cost only, not a verified account debit or available balance."""
    cost = raw.get("costDollars") if isinstance(raw, dict) else None
    total = cost.get("total") if isinstance(cost, dict) else None
    ok = type(total) in (int, float) and 0 <= total <= 1e12 and math.isfinite(total)
    return {"provider_reported_cost_usd": float(total) if ok else None,
            "public_list_price_estimate_usd": 0.004,
            "cost_above_published_estimate": (float(total) > 0.004000001) if ok else None,
            "account_debit": "unverified", "remaining_credits": "unverified",
            "provider_warnings_present": bool(raw.get("warnings")) if isinstance(raw, dict) else None,
            "provider_notices_present": bool(raw.get("notices")) if isinstance(raw, dict) else None}

def write_jsonl(rows: Iterable[dict]) -> None:
    lines = [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows]
    try:
        for line in lines:
            line.encode("utf-8", "strict")
    except UnicodeError:
        raise EvidenceError("invalid Unicode scalar in JSONL output") from None
    for line in lines:
        print(line)

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    audit = sub.add_parser("audit", help="offline evidence audit")
    audit.add_argument("--records", required=True, type=Path, nargs="+")
    audit.add_argument("--domains", required=True, type=Path)
    audit.add_argument("--as-of", required=True)
    audit.add_argument("--user-seen", type=Path)
    audit.add_argument("--format", choices=["json", "text"], default="text")
    imp = sub.add_parser("import-exa", help="offline import of saved Exa search results (metadata only)")
    imp.add_argument("--file", type=Path, required=True)
    imp.add_argument("--observed-at", required=True)
    for name, helptext in (
        ("plan-exa", "offline generate a single Exa public search request payload"),
        ("search-exa", "single opt-in Exa API call; never checks account billing or retries"),
    ):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--query", required=True)
        p.add_argument("--start-published")
        p.add_argument("--end-published")
        p.add_argument("--num-results", type=int, default=5)
        p.add_argument("--include-domain", action="append")
        if name == "search-exa":
            p.add_argument("--approve-one-query", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "audit":
            rows = [r for p in args.records for r in load_jsonl(p)]
            domains = domains_config(strict_json(args.domains.read_text(encoding="utf-8")))
            data = consolidate(rows, domains, parse_time(args.as_of), load_user_seen(args.user_seen))
            if args.format == "json":
                print(json.dumps(data, indent=2, ensure_ascii=False))
            else:
                for r in data:
                    fact = r["facts"]
                    scoped_offer = f'{r["provider"]}/{r["offer"]}'
                    if "scope" in r:
                        scoped_offer += f' [{r["scope"]}]'
                    print(f'{r["status"]:<18} {scoped_offer}  {fact.get("benefit", "unverified benefit")}')
                    timing_scope = ("  scope-timing=unresolved (group timestamps only)"
                                    if r["timing"].get("scope_comparability") == "unresolved" else "")
                    print(f'  expiry={fact.get("ends_at", "not established")}  first-scout={r["timing"]["first_scout_observed"] or "unknown"}{timing_scope}')
                    if r["missing_fields"]:
                        print("  missing=" + ", ".join(r["missing_fields"]))
                    if r["conflicts"]:
                        print("  conflicting=" + ", ".join(sorted(r["conflicts"])))
        elif args.command == "import-exa":
            if args.file.stat().st_size > MAX_SEARCH_BYTES:
                raise EvidenceError("import too large")
            write_jsonl(normalize_exa_results(strict_json(args.file.read_text(encoding="utf-8")), parse_time(args.observed_at)))
        else:
            payload = exa_payload(args.query, args.start_published, args.end_published,
                                  args.num_results, args.include_domain)
            if args.command == "plan-exa":
                print(json.dumps(payload, indent=2))
            else:
                if not args.approve_one_query:
                    raise EvidenceError("live operation requires --approve-one-query and verified funding; no request sent")
                key = os.environ.get("EXA_API_KEY", "")
                data = exa_search_once(payload, key)
                write_jsonl(normalize_exa_results(data, dt.datetime.now(dt.timezone.utc),
                                                 max_results=payload["numResults"],
                                                 domains=payload.get("includeDomains"), secret=key))
                print(json.dumps(cost_receipt(data)), file=sys.stderr)
        return 0
    except (EvidenceError, OSError, ValueError, RecursionError, OverflowError) as e:
        # Do not echo raw provider content, key, filesystem paths or exception payloads.
        print("OfferEvidence: " + (str(e) if isinstance(e, EvidenceError) else "input unavailable or invalid"), file=sys.stderr)
        return 2

if __name__ == "__main__":
    # Machine-readable output is UTF-8, even on redirected legacy-codepage pipes.
    # Do not reconfigure stdout for library callers or in-process tests.
    sys.stdout.reconfigure(encoding="utf-8", errors="strict")
    raise SystemExit(main())
