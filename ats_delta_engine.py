#!/usr/bin/env python3
"""
ats_delta_engine.py — Zero-Proxy Multi-ATS (Greenhouse / Lever / Ashby / SmartRecruiters)
Batch Harvesting & 6-Field Delta Intelligence Engine (Pure Python Stdlib, SQLite WAL + FTS5)

Design rules:
  - 0 residential proxies, 0 login cookies, 0 LinkedIn scraping, 0 recruiter PII
  - Respectful concurrency, per-ATS pacing, ETag/If-Modified-Since (304), 429 Retry-After backoff
  - 403 immediate skip (never bypass blocks)
  - Never stores/redistributes raw copyright JD bodies (facts + URLs + extracted signals only)
  - Tracks 6 core Delta decision fields:
      1. first_seen_at          (real observation timestamp, never overwritten)
      2. days_open              (observed days since first_seen_at; source_age_days tracked separately)
      3. repost_count           (closed >=3d & reposted same company+title_norm+location_norm, or reopened id)
      4. salary_min_usd / salary_max_usd / salary_band_delta  (FX-normalized annualized USD + % delta)
      5. tech_stack_delta       (newly introduced tech signals vs prior company baseline)
      6. visa_sponsor_verified  (honest tiered enum; optional --uk-sponsors-csv for official UK cross-check)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import datetime as dt
import html
import json
import random
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "ats_delta.sqlite3"
BRIEF_PATH = BASE_DIR / "latest_ats_delta_brief.md"
UA = "ATSDeltaIndex/1.0 (+https://kanyebow.com/optout; public-job-facts-index)"

# Curated high-signal seed list across all 4 major public JSON ATS platforms (83 companies)
SEED_COMPANIES: list[tuple[str, str]] = [
    # Greenhouse (35)
    ("greenhouse", "anthropic"),
    ("greenhouse", "stripe"),
    ("greenhouse", "cloudflare"),
    ("greenhouse", "datadog"),
    ("greenhouse", "figma"),
    ("greenhouse", "vercel"),
    ("greenhouse", "airbnb"),
    ("greenhouse", "coinbase"),
    ("greenhouse", "brex"),
    ("greenhouse", "gitlab"),
    ("greenhouse", "robinhood"),
    ("greenhouse", "intercom"),
    ("greenhouse", "airtable"),
    ("greenhouse", "gusto"),
    ("greenhouse", "webflow"),
    ("greenhouse", "retool"),
    ("greenhouse", "scaleai"),
    ("greenhouse", "doordash"),
    ("greenhouse", "discord"),
    ("greenhouse", "mongodb"),
    ("greenhouse", "twilio"),
    ("greenhouse", "okta"),
    ("greenhouse", "hubspot"),
    ("greenhouse", "dropbox"),
    ("greenhouse", "pinterest"),
    ("greenhouse", "reddit"),
    ("greenhouse", "instacart"),
    ("greenhouse", "lyft"),
    ("greenhouse", "duolingo"),
    ("greenhouse", "chime"),
    ("greenhouse", "mercury"),
    ("greenhouse", "plaid"),
    ("greenhouse", "affirm"),
    ("greenhouse", "flexport"),
    ("greenhouse", "checkr"),
    # Ashby (25)
    ("ashby", "openai"),
    ("ashby", "linear"),
    ("ashby", "ramp"),
    ("ashby", "perplexity"),
    ("ashby", "cursor"),
    ("ashby", "elevenlabs"),
    ("ashby", "harvey"),
    ("ashby", "cohere"),
    ("ashby", "supabase"),
    ("ashby", "posthog"),
    ("ashby", "clay"),
    ("ashby", "vanta"),
    ("ashby", "deel"),
    ("ashby", "replit"),
    ("ashby", "modal"),
    ("ashby", "pinecone"),
    ("ashby", "langchain"),
    ("ashby", "runway"),
    ("ashby", "suno"),
    ("ashby", "baseten"),
    ("ashby", "weightsandbiases"),
    ("ashby", "eleven-labs"),
    ("ashby", "cursor-anysphere"),
    ("ashby", "anysphere"),
    ("ashby", "resend"),
    # Lever (15)
    ("lever", "palantir"),
    ("lever", "spotify"),
    ("lever", "netflix"),
    ("lever", "kavak"),
    ("lever", "ro"),
    ("lever", "wealthfront"),
    ("lever", "benchling"),
    ("lever", "verkada"),
    ("lever", "zoox"),
    ("lever", "shieldai"),
    ("lever", "attentive"),
    ("lever", "rigetti"),
    ("lever", "mistral"),
    ("lever", "outreach"),
    ("lever", "nielsen"),
    # SmartRecruiters (8)
    ("smartrecruiters", "Visa"),
    ("smartrecruiters", "BoschGroup"),
    ("smartrecruiters", "Skechers"),
    ("smartrecruiters", "McDonalds"),
    ("smartrecruiters", "Ubisoft2"),
    ("smartrecruiters", "Square"),
    ("smartrecruiters", "Wise"),
    ("smartrecruiters", "ServiceNow"),
]

# Keep original 35 keywords intact for longitudinal comparability + high-value B2B additions
TECH_KEYWORDS: list[str] = [
    "mcp", "claude", "openai", "gemini", "llm", "agent", "rag", "pytorch", "cuda", "triton",
    "rust", "golang", "typescript", "python", "kubernetes", "terraform", "kafka", "flink",
    "snowflake", "clickhouse", "duckdb", "bigquery", "databricks", "dbt", "postgres", "redis",
    "graphql", "nextjs", "react", "swift", "salesforce", "hubspot", "stripe", "soc2", "hipaa",
    "vllm", "langgraph", "airflow", "ray", "opentelemetry", "iso27001", "fedramp", "gdpr",
    "netsuite", "workday", "adyen",
]
TECH_RE = {k: re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE) for k in TECH_KEYWORDS}

# B2B GTM procurement triggers (0 LLM cost)
INTENT_PATTERNS: dict[str, re.Pattern[str]] = {
    "first_security_hire": re.compile(
        r"\b(head of security|founding security|first security|vp of security|ciso|security lead)\b", re.IGNORECASE
    ),
    "compliance_push": re.compile(
        r"\b(soc\s*2|iso\s*27001|fedramp|hipaa|head of compliance|grc)\b", re.IGNORECASE
    ),
    "data_migration": re.compile(
        r"\bmigrat(?:e|ion|ing).{0,35}(?:snowflake|databricks|clickhouse|bigquery|dbt)\b", re.IGNORECASE
    ),
    "ai_infra_buildout": re.compile(
        r"\b(inference|vllm|cuda|gpu cluster|llm platform|founding ai|agent platform)\b", re.IGNORECASE
    ),
}

# PII scrubbing before anything is parsed or persisted
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s\-]?)?(?:\(?\d{3}\)?[\s\-]?)\d{3}[\s\-]?\d{4}")
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# Visa / remote / contractor regex
NO_VISA_RE = re.compile(
    r"\b(unable to sponsor|cannot sponsor|no (?:visa )?sponsorship|not offer.{0,20}sponsorship|"
    r"us citizens? only|without sponsorship|no h-?1b)\b",
    re.IGNORECASE,
)
VISA_RE = re.compile(
    r"\b(h-?1b|visa sponsor(?:ship)?(?: is)? available|we sponsor|sponsorship available|"
    r"work authorization sponsor|relocation and visa|skilled worker visa|blue card)\b",
    re.IGNORECASE,
)
CONTRACTOR_RE = re.compile(
    r"\b(independent contractor|b2b contract|anywhere in the world|global remote|work from anywhere)\b",
    re.IGNORECASE,
)
REMOTE_RE = re.compile(r"\b(remote|work from anywhere|distributed|anywhere in)\b", re.IGNORECASE)

# Salary fallback regex (matches "$160,000 - $210,000", "£85k-£110k", "€90,000–€120,000")
SAL_FALLBACK_RE = re.compile(
    r"(?P<cur>\$|£|€|USD|GBP|EUR|CAD|AUD)\s?(?P<min>\d{2,3}(?:,\d{3})+|\d{2,3}(?:\.\d+)?[kK])\s*"
    r"(?:[-–—]|to)+\s*"
    r"(?:\$|£|€|USD|GBP|EUR|CAD|AUD)?\s?(?P<max>\d{2,3}(?:,\d{3})+|\d{2,3}(?:\.\d+)?[kK])",
    re.IGNORECASE,
)
SYM_TO_CCY = {"$": "USD", "£": "GBP", "€": "EUR"}

# Indicative annual FX rates to USD (static offline table, clearly documented)
FX_TO_USD: dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,
    "GBP": 1.27,
    "CAD": 0.72,
    "AUD": 0.65,
    "CHF": 1.13,
    "SGD": 0.75,
    "NZD": 0.59,
    "SEK": 0.095,
    "NOK": 0.092,
    "DKK": 0.145,
    "PLN": 0.25,
    "BRL": 0.175,
    "MXN": 0.050,
    "INR": 0.012,
    "JPY": 0.0066,
    "ILS": 0.27,
    "HKD": 0.128,
}

# Per-ATS polite concurrency & spacing
ATS_SEMS: dict[str, threading.Semaphore] = {
    "greenhouse": threading.Semaphore(4),
    "lever": threading.Semaphore(3),
    "ashby": threading.Semaphore(3),
    "smartrecruiters": threading.Semaphore(3),  # Vendor hard max is 8
}
ATS_DELAY: dict[str, float] = {
    "greenhouse": 0.16,
    "lever": 0.20,
    "ashby": 0.22,
    "smartrecruiters": 0.25,
}
ATS_COOLDOWN_UNTIL: dict[str, float] = {}
COOLDOWN_LOCK = threading.Lock()
CORP_SUFFIX_RE = re.compile(r"\b(inc|llc|ltd|limited|corp|corporation|co|gmbh|plc|labs|hq|technologies|technology)\b\.?", re.I)


def norm_text(s: str) -> str:
    return NON_ALNUM_RE.sub(" ", (s or "").lower()).strip()


def norm_company_name(s: str) -> str:
    return WS_RE.sub(" ", CORP_SUFFIX_RE.sub("", norm_text(s))).strip()


def strip_html_and_pii(raw: str, max_len: int = 16000) -> str:
    if not raw:
        return ""
    txt = html.unescape(TAG_RE.sub(" ", raw[: max_len * 2]))
    txt = EMAIL_RE.sub("[redacted]", txt)
    txt = PHONE_RE.sub("[redacted]", txt)
    return WS_RE.sub(" ", txt).strip()[:max_len]


def _parse_money_token(tok: str) -> float:
    tok = tok.replace(",", "").strip().lower()
    if tok.endswith("k"):
        return float(tok[:-1]) * 1000.0
    return float(tok)


def extract_salary_fallback(clean_text: str) -> tuple[float | None, float | None, str]:
    m = SAL_FALLBACK_RE.search(clean_text)
    if not m:
        return None, None, ""
    try:
        lo = _parse_money_token(m.group("min"))
        hi = _parse_money_token(m.group("max"))
    except ValueError:
        return None, None, ""
    if lo <= 0 or hi <= 0 or lo > hi:
        return None, None, ""
    # Reject implausible annual figures (keeps hourly/noise out of fallback salary)
    if lo < 30000 or hi > 1500000:
        return None, None, ""
    raw_cur = m.group("cur").upper()
    ccy = SYM_TO_CCY.get(raw_cur, raw_cur)
    if ccy not in FX_TO_USD:
        return None, None, ""
    return lo, hi, ccy


def normalize_salary_usd(
    sal_min: float | None,
    sal_max: float | None,
    sal_ccy: str,
    interval: str = "",
) -> tuple[float | None, float | None]:
    if sal_min is None and sal_max is None:
        return None, None
    lo = sal_min if sal_min is not None else sal_max
    hi = sal_max if sal_max is not None else sal_min
    assert lo is not None and hi is not None
    if lo > hi:
        lo, hi = hi, lo

    iv = (interval or "").lower()
    if "hour" in iv:
        lo *= 2080.0
        hi *= 2080.0
    elif "month" in iv:
        lo *= 12.0
        hi *= 12.0
    elif "week" in iv:
        lo *= 52.0
        hi *= 52.0
    elif "day" in iv:
        lo *= 260.0
        hi *= 260.0
    elif lo > 0 and lo < 300 and hi < 500:
        # Clearly hourly if unlabelled & < $500
        lo *= 2080.0
        hi *= 2080.0

    ccy = (sal_ccy or "USD").upper().strip()
    rate = FX_TO_USD.get(ccy)
    if rate is None:
        return None, None
    lo_usd = round(lo * rate, 2)
    hi_usd = round(hi * rate, 2)
    # Sanity bounds for annual full-time compensation in USD
    if lo_usd < 10000 or hi_usd > 2500000:
        return None, None
    return lo_usd, hi_usd


def parse_source_age_days(published_at: str, now_dt: dt.datetime) -> int | None:
    if not published_at:
        return None
    s = published_at[:19]
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s[: len(fmt) + 2 if "%Y" in fmt and len(s) >= 10 else len(s)], fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            return max(0, (now_dt - d).days)
        except ValueError:
            continue
    return None


def classify_remote_visa(
    title: str,
    loc: str,
    workplace: str,
    clean_body: str,
    explicit_remote: bool,
    is_gov_sponsor: bool,
) -> tuple[int, str, int, str]:
    loc_l = f"{title} {loc} {workplace}".lower()
    is_remote = 1 if (explicit_remote or "remote" in loc_l or REMOTE_RE.search(f"{title} {loc}")) else 0
    if any(k in loc_l for k in ("worldwide", "anywhere", "global remote", "remote - global", "remote, global")):
        remote_scope = "global"
    elif "hybrid" in loc_l:
        remote_scope = "hybrid"
    elif is_remote:
        if any(k in loc_l for k in ("united states", " us ", "(us)", "remote - us", "san francisco", "new york", "usa")):
            remote_scope = "us_only"
        elif any(k in loc_l for k in ("europe", "emea", "eu ", " uk", "london", "berlin", "germany", "france")):
            remote_scope = "eu_only"
        else:
            remote_scope = "remote_unspecified"
    else:
        remote_scope = "onsite"

    blob = f"{title} {loc} {clean_body[:3500]}"
    if NO_VISA_RE.search(blob):
        visa_flag = 0
        visa_verified = "no_sponsorship"
    elif VISA_RE.search(blob):
        visa_flag = 1
        visa_verified = "verified_gov_plus_jd" if is_gov_sponsor else "jd_claims_sponsor"
    elif CONTRACTOR_RE.search(blob):
        visa_flag = 0
        visa_verified = "contractor_global"
    elif is_gov_sponsor:
        visa_flag = 0
        visa_verified = "verified_gov_only"
    else:
        visa_flag = 0
        visa_verified = "unverified"

    return is_remote, remote_scope, visa_flag, visa_verified


def extract_signals(title: str, clean_body: str) -> tuple[list[str], list[str]]:
    haystack = f"{title} {clean_body}"
    techs = [k for k, pat in TECH_RE.items() if pat.search(haystack)]
    intents = [k for k, pat in INTENT_PATTERNS.items() if pat.search(haystack)]
    return techs[:16], intents[:6]


def fetch_json_polite(
    ats: str,
    url: str,
    etag: str | None = None,
    last_modified: str | None = None,
    timeout: int = 10,
    max_retries: int = 2,
) -> tuple[Any, int, str | None, str | None, str | None, dict[str, str]]:
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    for attempt in range(max_retries + 1):
        with COOLDOWN_LOCK:
            cd_until = ATS_COOLDOWN_UNTIL.get(ats, 0.0)
        now = time.time()
        if cd_until > now:
            time.sleep(min(4.0, cd_until - now))

        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                rh = {k.lower(): v for k, v in resp.headers.items()}
                # SmartRecruiters proactive rate-limit throttling
                rem = rh.get("x-ratelimit-remaining")
                if rem and rem.isdigit() and int(rem) <= 2:
                    time.sleep(1.2)
                rem_conc = rh.get("x-ratelimit-concurrent-remaining")
                if rem_conc and rem_conc.isdigit() and int(rem_conc) <= 1:
                    time.sleep(0.8)
                body = resp.read().decode("utf-8", errors="ignore")
                return json.loads(body), status, None, rh.get("etag"), rh.get("last-modified"), rh
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                return None, 304, None, etag, last_modified, {}
            if exc.code in (429, 503):
                ra = exc.headers.get("Retry-After") if exc.headers else None
                wait = float(ra) if ra and ra.isdigit() else min(8.0, (2.0 ** attempt) + random.uniform(0.2, 0.7))
                wait = min(wait, 10.0)
                with COOLDOWN_LOCK:
                    ATS_COOLDOWN_UNTIL[ats] = max(ATS_COOLDOWN_UNTIL.get(ats, 0.0), time.time() + wait)
                if attempt < max_retries:
                    time.sleep(wait)
                    continue
                return None, exc.code, f"HTTP {exc.code}", None, None, {}
            if exc.code == 403:
                # Respectful immediate skip (never bypass blocks)
                return None, 403, "HTTP 403", None, None, {}
            return None, exc.code, f"HTTP {exc.code}", None, None, {}
        except Exception as exc:
            if attempt < max_retries and "timed out" not in str(exc).lower():
                time.sleep(0.5 + random.uniform(0.1, 0.4))
                continue
            return None, 0, str(exc)[:100], None, None, {}
    return None, 0, "max_retries", None, None, {}


def poll_company(
    ats: str,
    slug: str,
    region: str = "us",
    etag: str | None = None,
    last_modified: str | None = None,
    sr_max_pages: int = 5,
    is_gov_sponsor: bool = False,
) -> dict[str, Any]:
    t0 = time.time()
    jobs: list[dict[str, Any]] = []
    status = 0
    err: str | None = None
    new_etag: str | None = etag
    new_lm: str | None = last_modified
    sem = ATS_SEMS.get(ats) or ATS_SEMS["greenhouse"]

    with sem:
        time.sleep(ATS_DELAY.get(ats, 0.2) + random.uniform(0.02, 0.12))

        if ats == "greenhouse":
            host = "boards-api.eu.greenhouse.io" if region == "eu" else "boards-api.greenhouse.io"
            url = f"https://{host}/v1/boards/{slug}/jobs?content=true&pay_transparency=true"
            data, status, err, new_etag, new_lm, _ = fetch_json_polite(ats, url, etag, last_modified, timeout=12)
            if status == 404 and region == "eu":
                url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true&pay_transparency=true"
                data, status, err, new_etag, new_lm, _ = fetch_json_polite(ats, url, None, None, timeout=12)
                if status == 200:
                    region = "us"
            if status == 200 and isinstance(data, dict):
                for j in data.get("jobs") or []:
                    title = str(j.get("title") or "")[:180]
                    loc = str((j.get("location") or {}).get("name") or "")[:120]
                    depts = j.get("departments") or []
                    dept = str((depts[0] or {}).get("name") or "")[:80] if depts and isinstance(depts[0], dict) else ""
                    clean_body = strip_html_and_pii(str(j.get("content") or ""))
                    techs, intents = extract_signals(title, clean_body)
                    sal_min = sal_max = None
                    sal_ccy = ""
                    sal_interval = ""
                    ranges = j.get("pay_input_ranges") or []
                    if ranges and isinstance(ranges[0], dict):
                        r0 = ranges[0]
                        if r0.get("min_cents"):
                            sal_min = round(float(r0["min_cents"]) / 100.0, 2)
                        if r0.get("max_cents"):
                            sal_max = round(float(r0["max_cents"]) / 100.0, 2)
                        sal_ccy = str(r0.get("currency_type") or "USD")[:8]
                        sal_interval = str(r0.get("title") or r0.get("interval") or "")
                    if sal_min is None and sal_max is None:
                        sal_min, sal_max, sal_ccy = extract_salary_fallback(clean_body)
                    sal_min_usd, sal_max_usd = normalize_salary_usd(sal_min, sal_max, sal_ccy, sal_interval)
                    is_remote, remote_scope, visa_flag, visa_verified = classify_remote_visa(
                        title, loc, "", clean_body, False, is_gov_sponsor
                    )
                    jobs.append({
                        "ats": ats,
                        "company": slug,
                        "job_id": str(j.get("id") or ""),
                        "title": title,
                        "title_norm": norm_text(title),
                        "department": dept,
                        "location": loc,
                        "location_norm": norm_text(loc),
                        "is_remote": is_remote,
                        "remote_scope": remote_scope,
                        "employment_type": "full_time",
                        "visa_flag": visa_flag,
                        "visa_sponsor_verified": visa_verified,
                        "salary_min": sal_min,
                        "salary_max": sal_max,
                        "salary_currency": sal_ccy,
                        "salary_min_usd": sal_min_usd,
                        "salary_max_usd": sal_max_usd,
                        "tech_signals": ",".join(techs),
                        "intent_tags": ",".join(intents),
                        "published_at": str(j.get("updated_at") or "")[:19],
                        "job_url": str(j.get("absolute_url") or "")[:300],
                    })

        elif ats == "ashby":
            url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
            data, status, err, new_etag, new_lm, _ = fetch_json_polite(ats, url, etag, last_modified, timeout=12)
            if status == 200 and isinstance(data, dict):
                comp_root = data.get("compensation") or {}
                top_tiers = {
                    str(t.get("id")): t
                    for t in (comp_root.get("compensationTiers") or [])
                    if isinstance(t, dict) and t.get("id")
                }
                for j in data.get("jobs") or []:
                    if j.get("isListed") is False:
                        continue
                    title = str(j.get("title") or "")[:180]
                    loc = str(j.get("location") or "")[:120]
                    dept = str(j.get("department") or j.get("team") or "")[:80]
                    clean_body = strip_html_and_pii(
                        str(j.get("descriptionPlain") or j.get("descriptionHtml") or "")
                    )
                    techs, intents = extract_signals(title, f"{dept} {clean_body}")
                    explicit_rem = bool(j.get("isRemote")) or str(j.get("workplaceType") or "").lower() == "remote"
                    is_remote, remote_scope, visa_flag, visa_verified = classify_remote_visa(
                        title, loc, str(j.get("workplaceType") or ""), clean_body, explicit_rem, is_gov_sponsor
                    )
                    sal_min = sal_max = None
                    sal_ccy = ""
                    sal_interval = ""
                    comp = j.get("compensation") or {}
                    tiers = comp.get("compensationTiers") or []
                    if not tiers and str(j.get("id")) in top_tiers:
                        tiers = [top_tiers[str(j.get("id"))]]
                    if tiers and isinstance(tiers[0], dict):
                        for c in tiers[0].get("components") or []:
                            if isinstance(c, dict) and (c.get("minValue") or c.get("maxValue")):
                                sal_min = float(c["minValue"]) if c.get("minValue") is not None else None
                                sal_max = float(c.get("maxValue") or sal_min) if sal_min is not None else (
                                    float(c["maxValue"]) if c.get("maxValue") is not None else None
                                )
                                sal_ccy = str(c.get("currencyCode") or "USD")[:8]
                                sal_interval = str(c.get("interval") or "")
                                break
                    if sal_min is None and sal_max is None:
                        sal_min, sal_max, sal_ccy = extract_salary_fallback(clean_body)
                    sal_min_usd, sal_max_usd = normalize_salary_usd(sal_min, sal_max, sal_ccy, sal_interval)
                    jobs.append({
                        "ats": ats,
                        "company": slug,
                        "job_id": str(j.get("id") or ""),
                        "title": title,
                        "title_norm": norm_text(title),
                        "department": dept,
                        "location": loc,
                        "location_norm": norm_text(loc),
                        "is_remote": is_remote,
                        "remote_scope": remote_scope,
                        "employment_type": str(j.get("employmentType") or "FullTime")[:40],
                        "visa_flag": visa_flag,
                        "visa_sponsor_verified": visa_verified,
                        "salary_min": sal_min,
                        "salary_max": sal_max,
                        "salary_currency": sal_ccy,
                        "salary_min_usd": sal_min_usd,
                        "salary_max_usd": sal_max_usd,
                        "tech_signals": ",".join(techs),
                        "intent_tags": ",".join(intents),
                        "published_at": str(j.get("publishedAt") or "")[:19],
                        "job_url": str(j.get("jobUrl") or j.get("applyUrl") or "")[:300],
                    })

        elif ats == "lever":
            host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
            url = f"https://{host}/v0/postings/{slug}?mode=json"
            data, status, err, new_etag, new_lm, _ = fetch_json_polite(ats, url, etag, last_modified, timeout=12)
            if status == 404 and region == "us":
                url_eu = f"https://api.eu.lever.co/v0/postings/{slug}?mode=json"
                data, status, err, new_etag, new_lm, _ = fetch_json_polite(ats, url_eu, None, None, timeout=12)
                if status == 200:
                    region = "eu"
            if status == 200 and isinstance(data, list):
                for j in data:
                    title = str(j.get("text") or "")[:180]
                    cats = j.get("categories") or {}
                    loc = str(cats.get("location") or "")[:120]
                    dept = str(cats.get("department") or cats.get("team") or "")[:80]
                    clean_body = strip_html_and_pii(str(j.get("descriptionPlain") or ""))
                    techs, intents = extract_signals(title, clean_body)
                    wp = str(j.get("workplaceType") or "")
                    is_remote, remote_scope, visa_flag, visa_verified = classify_remote_visa(
                        title, loc, wp, clean_body, wp.lower() == "remote", is_gov_sponsor
                    )
                    sr = j.get("salaryRange") or {}
                    sal_min = float(sr["min"]) if sr.get("min") else None
                    sal_max = float(sr["max"]) if sr.get("max") else None
                    sal_ccy = str(sr.get("currency") or "")[:8]
                    sal_interval = str(sr.get("interval") or "")
                    if sal_min is None and sal_max is None:
                        sal_min, sal_max, sal_ccy = extract_salary_fallback(clean_body)
                    sal_min_usd, sal_max_usd = normalize_salary_usd(sal_min, sal_max, sal_ccy, sal_interval)
                    created_ms = j.get("createdAt")
                    pub = (
                        dt.datetime.fromtimestamp(created_ms / 1000.0, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                        if isinstance(created_ms, (int, float)) else ""
                    )
                    jobs.append({
                        "ats": ats,
                        "company": slug,
                        "job_id": str(j.get("id") or ""),
                        "title": title,
                        "title_norm": norm_text(title),
                        "department": dept,
                        "location": loc,
                        "location_norm": norm_text(loc),
                        "is_remote": is_remote,
                        "remote_scope": remote_scope,
                        "employment_type": str(cats.get("commitment") or "full_time")[:40],
                        "visa_flag": visa_flag,
                        "visa_sponsor_verified": visa_verified,
                        "salary_min": sal_min,
                        "salary_max": sal_max,
                        "salary_currency": sal_ccy,
                        "salary_min_usd": sal_min_usd,
                        "salary_max_usd": sal_max_usd,
                        "tech_signals": ",".join(techs),
                        "intent_tags": ",".join(intents),
                        "published_at": pub,
                        "job_url": str(j.get("hostedUrl") or "")[:300],
                    })

        elif ats == "smartrecruiters":
            offset = 0
            limit = 100
            for page in range(max(1, sr_max_pages)):
                url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit={limit}&offset={offset}"
                data, st, p_err, p_etag, p_lm, _ = fetch_json_polite(
                    ats, url, etag if page == 0 else None, last_modified if page == 0 else None, timeout=10
                )
                status = st
                err = p_err
                if page == 0:
                    new_etag, new_lm = p_etag, p_lm
                if st == 304:
                    break
                if st != 200 or not isinstance(data, dict):
                    if page > 0 and jobs:
                        status = 200
                        err = None
                    break
                items = data.get("content") or []
                for j in items:
                    title = str(j.get("name") or "")[:180]
                    loc_obj = j.get("location") or {}
                    loc = str(loc_obj.get("fullLocation") or loc_obj.get("city") or "")[:120]
                    dept = str((j.get("department") or {}).get("label") or "")[:80]
                    wp = "remote" if loc_obj.get("remote") else ("hybrid" if loc_obj.get("hybrid") else "onsite")
                    techs, intents = extract_signals(title, dept)
                    is_remote, remote_scope, visa_flag, visa_verified = classify_remote_visa(
                        title, loc, wp, "", bool(loc_obj.get("remote")), is_gov_sponsor
                    )
                    jid = str(j.get("id") or "")
                    jobs.append({
                        "ats": ats,
                        "company": slug,
                        "job_id": jid,
                        "title": title,
                        "title_norm": norm_text(title),
                        "department": dept,
                        "location": loc,
                        "location_norm": norm_text(loc),
                        "is_remote": is_remote,
                        "remote_scope": remote_scope,
                        "employment_type": str((j.get("typeOfEmployment") or {}).get("label") or "full_time")[:40],
                        "visa_flag": visa_flag,
                        "visa_sponsor_verified": visa_verified,
                        "salary_min": None,
                        "salary_max": None,
                        "salary_currency": "",
                        "salary_min_usd": None,
                        "salary_max_usd": None,
                        "tech_signals": ",".join(techs),
                        "intent_tags": ",".join(intents),
                        "published_at": str(j.get("releasedDate") or "")[:19],
                        "job_url": f"https://jobs.smartrecruiters.com/{slug}/{jid}",
                    })
                total_found = int(data.get("totalFound") or 0)
                offset += limit
                if not items or offset >= total_found:
                    break
                time.sleep(0.18)

    return {
        "ats": ats,
        "slug": slug,
        "region": region,
        "not_modified": status == 304,
        "ok": status == 200 and len(jobs) > 0,
        "status": status,
        "error": err,
        "etag": new_etag,
        "last_modified": new_lm,
        "elapsed_ms": int((time.time() - t0) * 1000),
        "jobs": jobs,
    }


def init_and_migrate_db(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS companies (
            ats TEXT NOT NULL,
            slug TEXT NOT NULL,
            region TEXT DEFAULT 'us',
            last_status INTEGER DEFAULT 0,
            active_jobs INTEGER DEFAULT 0,
            last_polled_at TEXT,
            opt_out INTEGER DEFAULT 0,
            PRIMARY KEY (ats, slug)
        );

        CREATE TABLE IF NOT EXISTS jobs (
            ats TEXT NOT NULL,
            company TEXT NOT NULL,
            job_id TEXT NOT NULL,
            title TEXT,
            department TEXT,
            location TEXT,
            is_remote INTEGER DEFAULT 0,
            visa_flag INTEGER DEFAULT 0,
            salary_min REAL,
            salary_max REAL,
            salary_currency TEXT,
            tech_signals TEXT,
            published_at TEXT,
            job_url TEXT,
            first_seen_at TEXT,
            last_seen_at TEXT,
            is_active INTEGER DEFAULT 1,
            PRIMARY KEY (ats, company, job_id)
        );

        CREATE TABLE IF NOT EXISTS job_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_ts TEXT NOT NULL,
            event_type TEXT NOT NULL,
            ats TEXT NOT NULL,
            company TEXT NOT NULL,
            job_id TEXT NOT NULL,
            title TEXT,
            detail TEXT
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS jobs_fts USING fts5(
            title, department, location, tech_signals, company,
            content='jobs', content_rowid='rowid'
        );

        CREATE TRIGGER IF NOT EXISTS jobs_ai AFTER INSERT ON jobs BEGIN
            INSERT INTO jobs_fts(rowid, title, department, location, tech_signals, company)
            VALUES (new.rowid, new.title, new.department, new.location, new.tech_signals, new.company);
        END;
        CREATE TRIGGER IF NOT EXISTS jobs_ad AFTER DELETE ON jobs BEGIN
            INSERT INTO jobs_fts(jobs_fts, rowid, title, department, location, tech_signals, company)
            VALUES ('delete', old.rowid, old.title, old.department, old.location, old.tech_signals, old.company);
        END;
        CREATE TRIGGER IF NOT EXISTS jobs_au AFTER UPDATE ON jobs BEGIN
            INSERT INTO jobs_fts(jobs_fts, rowid, title, department, location, tech_signals, company)
            VALUES ('delete', old.rowid, old.title, old.department, old.location, old.tech_signals, old.company);
            INSERT INTO jobs_fts(rowid, title, department, location, tech_signals, company)
            VALUES (new.rowid, new.title, new.department, new.location, new.tech_signals, new.company);
        END;
        """
    )

    # Safe incremental migrations preserving all existing rows & FTS5 triggers
    comp_cols = {r[1] for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
    for col, ctype in [
        ("domain", "TEXT"),
        ("display_name", "TEXT"),
        ("discovery_source", "TEXT"),
        ("poll_tier", "TEXT DEFAULT 'probe'"),
        ("consec_404s", "INTEGER DEFAULT 0"),
        ("last_etag", "TEXT"),
        ("last_modified", "TEXT"),
        ("first_discovered_at", "TEXT"),
        ("is_gov_sponsor", "INTEGER DEFAULT 0"),
    ]:
        if col not in comp_cols:
            conn.execute(f"ALTER TABLE companies ADD COLUMN {col} {ctype}")

    job_cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    for col, ctype in [
        ("title_norm", "TEXT"),
        ("location_norm", "TEXT"),
        ("remote_scope", "TEXT"),
        ("employment_type", "TEXT"),
        ("salary_min_usd", "REAL"),
        ("salary_max_usd", "REAL"),
        ("salary_band_delta", "REAL"),
        ("days_open", "INTEGER DEFAULT 0"),
        ("source_age_days", "INTEGER"),
        ("repost_count", "INTEGER DEFAULT 0"),
        ("tech_stack_delta", "TEXT DEFAULT ''"),
        ("intent_tags", "TEXT DEFAULT ''"),
        ("visa_sponsor_verified", "TEXT DEFAULT 'unverified'"),
        ("is_ghost_risk", "INTEGER DEFAULT 0"),
    ]:
        if col not in job_cols:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {ctype}")

    ev_cols = {r[1] for r in conn.execute("PRAGMA table_info(job_events)").fetchall()}
    for col, ctype in [
        ("days_open", "INTEGER DEFAULT 0"),
        ("repost_count", "INTEGER DEFAULT 0"),
        ("salary_band_delta", "REAL"),
        ("tech_stack_delta", "TEXT DEFAULT ''"),
        ("visa_sponsor_verified", "TEXT DEFAULT 'unverified'"),
    ]:
        if col not in ev_cols:
            conn.execute(f"ALTER TABLE job_events ADD COLUMN {col} {ctype}")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_active_comp ON jobs(ats, company, is_active)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_role_norm ON jobs(company, title_norm, location_norm)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_companies_tier ON companies(poll_tier, active_jobs)")
    conn.commit()


def load_uk_sponsors(csv_path: Path | None) -> set[str]:
    if not csv_path or not csv_path.exists():
        return set()
    names: set[str] = set()
    with csv_path.open("r", encoding="utf-8-sig", errors="ignore") as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if row and row[0].strip():
                n = norm_company_name(row[0])
                if len(n) >= 3:
                    names.add(n)
    return names


def select_companies(
    conn: sqlite3.Connection,
    from_db: bool,
    max_companies: int | None,
    ats_filter: str | None,
    unpolled_only: bool,
    stratify: bool,
) -> list[dict[str, Any]]:
    if not from_db:
        targets = SEED_COMPANIES
        if ats_filter:
            targets = [(a, s) for a, s in targets if a == ats_filter]
        if max_companies:
            targets = targets[:max_companies]
        out = []
        for a, s in targets:
            row = conn.execute(
                "SELECT region, last_etag, last_modified, opt_out, is_gov_sponsor FROM companies WHERE ats=? AND slug=?",
                (a, s),
            ).fetchone()
            if row and row[3] == 1:
                continue
            out.append({
                "ats": a,
                "slug": s,
                "region": (row[0] if row and row[0] else "us"),
                "etag": row[1] if row else None,
                "last_modified": row[2] if row else None,
                "is_gov_sponsor": bool(row[4]) if row else False,
            })
        return out

    where = ["COALESCE(opt_out, 0) = 0", "COALESCE(poll_tier, 'probe') != 'quarantine'"]
    params: list[Any] = []
    if ats_filter:
        where.append("ats = ?")
        params.append(ats_filter)
    if unpolled_only:
        where.append("last_status = 0")

    rows = conn.execute(
        f"""
        SELECT ats, slug, COALESCE(region, 'us'), last_etag, last_modified,
               COALESCE(active_jobs, 0), COALESCE(last_status, 0),
               COALESCE(discovery_source, ''), COALESCE(is_gov_sponsor, 0)
        FROM companies
        WHERE {' AND '.join(where)}
        ORDER BY
            CASE
                WHEN active_jobs > 0 THEN 0
                WHEN discovery_source LIKE 'simplify%' THEN 1
                WHEN discovery_source = 'yc_oss+storesignalhq_ccby4' THEN 2
                WHEN discovery_source = 'storesignalhq_ccby4' THEN 3
                WHEN discovery_source LIKE 'commoncrawl%' THEN 4
                WHEN discovery_source = 'seed_v1' THEN 5
                WHEN discovery_source = 'yc_oss' THEN 6
                ELSE 7
            END,
            active_jobs DESC,
            CASE WHEN last_status = 0 THEN 0 ELSE 1 END,
            COALESCE(last_polled_at, '') ASC
        """,
        params,
    ).fetchall()

    def to_item(r: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "ats": r[0],
            "slug": r[1],
            "region": r[2],
            "etag": r[3],
            "last_modified": r[4],
            "active_jobs": r[5],
            "last_status": r[6],
            "discovery_source": r[7],
            "is_gov_sponsor": bool(r[8]),
        }

    if not max_companies or max_companies >= len(rows):
        return [to_item(r) for r in rows]

    if not stratify or ats_filter:
        return [to_item(r) for r in rows[:max_companies]]

    # First include already-verified active companies (up to max_companies),
    # then round-robin stratify unpolled candidates across all 4 ATS platforms for balanced scale-out.
    selected: list[dict[str, Any]] = []
    buckets: dict[str, list[dict[str, Any]]] = {"greenhouse": [], "ashby": [], "lever": [], "smartrecruiters": []}
    for r in rows:
        item = to_item(r)
        if item["active_jobs"] > 0 and len(selected) < max_companies:
            selected.append(item)
        else:
            buckets.setdefault(item["ats"], []).append(item)

    idx = 0
    order = ["greenhouse", "ashby", "lever", "smartrecruiters"]
    while len(selected) < max_companies:
        progressed = False
        for a in order:
            b = buckets.get(a) or []
            if idx < len(b):
                selected.append(b[idx])
                progressed = True
                if len(selected) >= max_companies:
                    break
        if not progressed:
            break
        idx += 1
    return selected


def sync_and_diff(conn: sqlite3.Connection, poll_results: list[dict[str, Any]]) -> dict[str, int]:
    now_dt = dt.datetime.now(dt.timezone.utc)
    now = now_dt.strftime("%Y-%m-%dT%H:%M:%S")
    stats = {
        "opened": 0,
        "reopened": 0,
        "reposted": 0,
        "closed": 0,
        "salary_changed": 0,
        "stack_delta_jobs": 0,
        "not_modified_304": 0,
        "http_403": 0,
        "http_404": 0,
        "http_429": 0,
    }

    for res in poll_results:
        ats, slug = res["ats"], res["slug"]
        st = int(res["status"])
        if st == 304:
            stats["not_modified_304"] += 1
            conn.execute(
                "UPDATE companies SET last_polled_at=?, last_status=304 WHERE ats=? AND slug=?",
                (now, ats, slug),
            )
            continue
        if st == 403:
            stats["http_403"] += 1
        elif st == 404:
            stats["http_404"] += 1
        elif st == 429:
            stats["http_429"] += 1

        prev_comp = conn.execute(
            "SELECT consec_404s, active_jobs, poll_tier FROM companies WHERE ats=? AND slug=?",
            (ats, slug),
        ).fetchone()
        prev_404s = int(prev_comp[0] or 0) if prev_comp else 0
        prev_active_jobs = int(prev_comp[1] or 0) if prev_comp else 0

        if res["ok"]:
            consec_404s = 0
            active_cnt = len(res["jobs"])
            tier = "hot" if active_cnt >= 50 else "warm"
        elif st in (404, 410):
            consec_404s = prev_404s + 1
            active_cnt = 0
            tier = "quarantine" if consec_404s >= 3 else "probe"
        elif st == 200 and len(res["jobs"]) == 0:
            consec_404s = 0
            active_cnt = 0
            tier = "cold"
        else:
            # Transient error / 429 / 403: do NOT wipe previous active jobs!
            consec_404s = prev_404s
            active_cnt = prev_active_jobs
            tier = prev_comp[2] if prev_comp and prev_comp[2] else "probe"

        conn.execute(
            """
            INSERT INTO companies (ats, slug, region, last_status, active_jobs, last_polled_at,
                                   poll_tier, consec_404s, last_etag, last_modified, discovery_source, first_discovered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'seed_v1', ?)
            ON CONFLICT(ats, slug) DO UPDATE SET
                region=excluded.region,
                last_status=excluded.last_status,
                active_jobs=excluded.active_jobs,
                last_polled_at=excluded.last_polled_at,
                poll_tier=excluded.poll_tier,
                consec_404s=excluded.consec_404s,
                last_etag=COALESCE(excluded.last_etag, companies.last_etag),
                last_modified=COALESCE(excluded.last_modified, companies.last_modified)
            """,
            (ats, slug, res["region"], st, active_cnt, now, tier, consec_404s, res["etag"], res["last_modified"], now),
        )

        if not res["ok"]:
            continue

        # Snapshot existing jobs for this company
        existing_rows = conn.execute(
            """
            SELECT job_id, is_active, salary_min, salary_max, salary_min_usd, salary_max_usd,
                   title, tech_signals, first_seen_at, repost_count, salary_band_delta,
                   title_norm, location_norm, last_seen_at
            FROM jobs WHERE ats=? AND company=?
            """,
            (ats, slug),
        ).fetchall()

        existing: dict[str, tuple[Any, ...]] = {r[0]: r for r in existing_rows}
        # Baseline company tech stack from previously stored rows (empty for brand-new company)
        had_baseline = len(existing_rows) > 0
        baseline_tech: set[str] = set()
        closed_role_history: dict[tuple[str, str], str] = {}
        for r in existing_rows:
            if r[7]:
                for t in r[7].split(","):
                    if t:
                        baseline_tech.add(t)
            if r[1] == 0 and r[11]:
                closed_role_history[(r[11], r[12] or "")] = r[13] or ""

        seen_ids: set[str] = set()

        for j in res["jobs"]:
            jid = j["job_id"]
            if not jid:
                continue
            j["title"] = strip_html_and_pii(j.get("title", ""), max_len=240)
            j["department"] = strip_html_and_pii(j.get("department", ""), max_len=160)
            j["location"] = strip_html_and_pii(j.get("location", ""), max_len=200)
            j["title_norm"] = norm_text(j["title"])
            j["location_norm"] = norm_text(j["location"])
            seen_ids.add(jid)
            cur_techs = [t for t in j["tech_signals"].split(",") if t]
            src_age = parse_source_age_days(j["published_at"], now_dt)

            if jid not in existing:
                # Detect repost: same (title_norm, location_norm) closed >= 3 days ago
                role_key = (j["title_norm"], j["location_norm"])
                repost_cnt = 0
                prev_closed_ts = closed_role_history.get(role_key)
                if prev_closed_ts:
                    gap = parse_source_age_days(prev_closed_ts, now_dt)
                    if gap is not None and gap >= 3:
                        repost_cnt = 1
                        stats["reposted"] += 1

                # Tech stack delta: new technologies introduced by this company vs prior baseline
                delta_techs = [t for t in cur_techs if had_baseline and t not in baseline_tech]
                tech_delta_str = ",".join(delta_techs)
                if delta_techs:
                    stats["stack_delta_jobs"] += 1
                    baseline_tech.update(delta_techs)

                days_open = 0
                is_ghost = 0
                stats["opened"] += 1
                ev_type = "reposted" if repost_cnt > 0 else "opened"

                conn.execute(
                    """
                    INSERT INTO jobs (
                        ats, company, job_id, title, department, location, is_remote, visa_flag,
                        salary_min, salary_max, salary_currency, tech_signals, published_at, job_url,
                        first_seen_at, last_seen_at, is_active,
                        title_norm, location_norm, remote_scope, employment_type,
                        salary_min_usd, salary_max_usd, salary_band_delta,
                        days_open, source_age_days, repost_count, tech_stack_delta,
                        intent_tags, visa_sponsor_verified, is_ghost_risk
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1,
                              ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        j["ats"], j["company"], jid, j["title"], j["department"], j["location"],
                        j["is_remote"], j["visa_flag"], j["salary_min"], j["salary_max"], j["salary_currency"],
                        j["tech_signals"], j["published_at"], j["job_url"], now, now,
                        j["title_norm"], j["location_norm"], j["remote_scope"], j["employment_type"],
                        j["salary_min_usd"], j["salary_max_usd"],
                        days_open, src_age, repost_cnt, tech_delta_str,
                        j["intent_tags"], j["visa_sponsor_verified"], is_ghost,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO job_events
                        (event_ts, event_type, ats, company, job_id, title, detail,
                         days_open, repost_count, salary_band_delta, tech_stack_delta, visa_sponsor_verified)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (now, ev_type, ats, slug, jid, j["title"], j["tech_signals"],
                     days_open, repost_cnt, tech_delta_str, j["visa_sponsor_verified"]),
                )
            else:
                er = existing[jid]
                was_active = er[1]
                old_min_usd, old_max_usd = er[4], er[5]
                old_techs = {t for t in (er[7] or "").split(",") if t}
                first_seen = er[8] or now
                repost_cnt = int(er[9] or 0)
                sal_delta = er[10]
                old_last_seen = er[13] or now

                days_open = parse_source_age_days(first_seen, now_dt) or 0

                if was_active == 0:
                    gap = parse_source_age_days(old_last_seen, now_dt) or 0
                    repost_cnt += 1 if gap >= 3 else 0
                    stats["reopened"] += 1
                    conn.execute(
                        """
                        INSERT INTO job_events
                            (event_ts, event_type, ats, company, job_id, title, detail,
                             days_open, repost_count, salary_band_delta, tech_stack_delta, visa_sponsor_verified)
                        VALUES (?, 'reopened', ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
                        """,
                        (now, ats, slug, jid, j["title"], j["tech_signals"],
                         days_open, repost_cnt, sal_delta, j["visa_sponsor_verified"]),
                    )

                # Compute midpoint % salary delta in USD when both old & new USD bands exist
                new_min_usd, new_max_usd = j["salary_min_usd"], j["salary_max_usd"]
                if old_min_usd and new_min_usd:
                    old_mid = (float(old_min_usd) + float(old_max_usd or old_min_usd)) / 2.0
                    new_mid = (float(new_min_usd) + float(new_max_usd or new_min_usd)) / 2.0
                    if old_mid > 0 and abs(new_mid - old_mid) / old_mid >= 0.02:
                        sal_delta = round((new_mid - old_mid) / old_mid, 4)
                        stats["salary_changed"] += 1
                        conn.execute(
                            """
                            INSERT INTO job_events
                                (event_ts, event_type, ats, company, job_id, title, detail,
                                 days_open, repost_count, salary_band_delta, tech_stack_delta, visa_sponsor_verified)
                            VALUES (?, 'salary_change', ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
                            """,
                            (now, ats, slug, jid, j["title"], f"{int(old_mid)}->{int(new_mid)} ({sal_delta:+.1%})",
                             days_open, repost_cnt, sal_delta, j["visa_sponsor_verified"]),
                        )

                # Job-level tech stack additions (only on newly added keywords vs prior job state)
                added_techs = [t for t in cur_techs if t not in old_techs]
                tech_delta_str = ",".join(added_techs)
                if added_techs and old_techs:
                    stats["stack_delta_jobs"] += 1

                is_ghost = 1 if (days_open >= 30 and not sal_delta) else 0
                conn.execute(
                    """
                    UPDATE jobs SET
                        title=?, department=?, location=?, is_remote=?, visa_flag=?,
                        salary_min=?, salary_max=?, salary_currency=?, tech_signals=?,
                        published_at=?, job_url=?, last_seen_at=?, is_active=1,
                        title_norm=?, location_norm=?, remote_scope=?, employment_type=?,
                        salary_min_usd=COALESCE(?, salary_min_usd),
                        salary_max_usd=COALESCE(?, salary_max_usd),
                        salary_band_delta=?,
                        days_open=?, source_age_days=?, repost_count=?,
                        tech_stack_delta=CASE WHEN ? != '' THEN ? ELSE tech_stack_delta END,
                        intent_tags=?, visa_sponsor_verified=?, is_ghost_risk=?
                    WHERE ats=? AND company=? AND job_id=?
                    """,
                    (
                        j["title"], j["department"], j["location"], j["is_remote"], j["visa_flag"],
                        j["salary_min"], j["salary_max"], j["salary_currency"], j["tech_signals"],
                        j["published_at"], j["job_url"], now,
                        j["title_norm"], j["location_norm"], j["remote_scope"], j["employment_type"],
                        new_min_usd, new_max_usd, sal_delta,
                        days_open, src_age, repost_cnt,
                        tech_delta_str, tech_delta_str,
                        j["intent_tags"], j["visa_sponsor_verified"], is_ghost,
                        ats, slug, jid,
                    ),
                )

        # Mark vanished active jobs as closed
        for old_jid, er in existing.items():
            if er[1] == 1 and old_jid not in seen_ids:
                stats["closed"] += 1
                days_open = parse_source_age_days(er[8] or now, now_dt) or 0
                conn.execute(
                    "UPDATE jobs SET is_active=0, days_open=? WHERE ats=? AND company=? AND job_id=?",
                    (days_open, ats, slug, old_jid),
                )
                conn.execute(
                    """
                    INSERT INTO job_events
                        (event_ts, event_type, ats, company, job_id, title, detail, days_open, repost_count)
                    VALUES (?, 'closed', ?, ?, ?, ?, '', ?, ?)
                    """,
                    (now, ats, slug, old_jid, er[6], days_open, int(er[9] or 0)),
                )

    conn.commit()
    return stats


def export_jsonl(conn: sqlite3.Connection, out_path: Path, events_out_path: Path | None = None) -> tuple[int, int]:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    jobs_cnt = 0
    cols = [
        "ats", "company", "job_id", "title", "department", "location",
        "is_remote", "remote_scope", "employment_type",
        "salary_min_usd", "salary_max_usd", "salary_currency", "salary_band_delta",
        "tech_signals", "tech_stack_delta", "intent_tags",
        "visa_flag", "visa_sponsor_verified",
        "published_at", "first_seen_at", "last_seen_at",
        "days_open", "source_age_days", "repost_count", "is_ghost_risk", "job_url",
    ]
    with out_path.open("w", encoding="utf-8") as f:
        for row in conn.execute(f"SELECT {', '.join(cols)} FROM jobs WHERE is_active=1 ORDER BY last_seen_at DESC"):
            rec = dict(zip(cols, row))
            rec["tech_signals"] = [t for t in (rec["tech_signals"] or "").split(",") if t]
            rec["tech_stack_delta"] = [t for t in (rec["tech_stack_delta"] or "").split(",") if t]
            rec["intent_tags"] = [t for t in (rec["intent_tags"] or "").split(",") if t]
            rec["is_remote"] = bool(rec["is_remote"])
            rec["is_ghost_risk"] = bool(rec["is_ghost_risk"])
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            jobs_cnt += 1

    ev_cnt = 0
    if events_out_path:
        events_out_path.parent.mkdir(parents=True, exist_ok=True)
        ev_cols = [
            "event_ts", "event_type", "ats", "company", "job_id", "title", "detail",
            "days_open", "repost_count", "salary_band_delta", "tech_stack_delta", "visa_sponsor_verified",
        ]
        with events_out_path.open("w", encoding="utf-8") as f:
            for row in conn.execute(f"SELECT {', '.join(ev_cols)} FROM job_events ORDER BY id DESC LIMIT 5000"):
                rec = dict(zip(ev_cols, row))
                rec["tech_stack_delta"] = [t for t in (rec["tech_stack_delta"] or "").split(",") if t]
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                ev_cnt += 1
    return jobs_cnt, ev_cnt


def write_brief(
    conn: sqlite3.Connection,
    elapsed: float,
    polled_cnt: int,
    ok_cnt: int,
    diff_stats: dict[str, int],
) -> None:
    by_ats = conn.execute(
        "SELECT ats, COUNT(*), SUM(active_jobs) FROM companies WHERE active_jobs > 0 GROUP BY ats ORDER BY SUM(active_jobs) DESC"
    ).fetchall()
    total_tracked_cos = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    total_active_cos = conn.execute("SELECT COUNT(*) FROM companies WHERE active_jobs > 0").fetchone()[0]
    total_active = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active=1").fetchone()[0]
    remote_cnt = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active=1 AND is_remote=1").fetchone()[0]
    sal_usd_cnt = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active=1 AND salary_min_usd IS NOT NULL").fetchone()[0]
    sal_raw_cnt = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active=1 AND salary_min IS NOT NULL").fetchone()[0]
    ghost_obs_cnt = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active=1 AND is_ghost_risk=1").fetchone()[0]
    stale_src_cnt = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active=1 AND source_age_days >= 60").fetchone()[0]
    repost_cnt = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active=1 AND repost_count > 0").fetchone()[0]
    delta_stack_cnt = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE is_active=1 AND tech_stack_delta IS NOT NULL AND tech_stack_delta != ''"
    ).fetchone()[0]
    intent_cnt = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE is_active=1 AND intent_tags IS NOT NULL AND intent_tags != ''"
    ).fetchone()[0]
    visa_dist = conn.execute(
        "SELECT COALESCE(visa_sponsor_verified, 'unverified'), COUNT(*) FROM jobs WHERE is_active=1 GROUP BY 1 ORDER BY 2 DESC"
    ).fetchall()

    top_companies = conn.execute(
        "SELECT ats, slug, active_jobs FROM companies WHERE active_jobs > 0 ORDER BY active_jobs DESC LIMIT 20"
    ).fetchall()

    tech_jobs: dict[str, int] = {}
    tech_cos: dict[str, set[str]] = {}
    for comp, sigs in conn.execute("SELECT company, tech_signals FROM jobs WHERE is_active=1 AND tech_signals != ''"):
        for s in sigs.split(","):
            if not s:
                continue
            tech_jobs[s] = tech_jobs.get(s, 0) + 1
            tech_cos.setdefault(s, set()).add(comp)
    ranked_tech = sorted(tech_jobs.items(), key=lambda x: (len(tech_cos[x[0]]), x[1]), reverse=True)[:22]

    focus_keys = ["mcp", "agent", "claude", "openai", "rust", "snowflake", "llm", "cuda", "clickhouse", "duckdb"]
    focus_lines = [
        f"| `{k}` | {len(tech_cos.get(k, set()))} | {tech_jobs.get(k, 0):,} |"
        for k in focus_keys
    ]

    top_salary_samples = conn.execute(
        """
        SELECT company, ats, title, salary_min_usd, salary_max_usd, location, source_age_days
        FROM jobs
        WHERE is_active=1 AND salary_min_usd IS NOT NULL
          AND salary_min_usd >= 180000 AND salary_max_usd <= 1500000
        ORDER BY salary_max_usd DESC, salary_min_usd DESC LIMIT 12
        """
    ).fetchall()

    lines = [
        f"# ATS-Delta 四大平台零代理扩量实时采集简报（{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}）",
        "",
        f"- **本轮耗时**：`{elapsed:.1f}s` ｜ **本轮探测**：`{polled_cnt}` 家（有效新通/在线 `{ok_cnt}` 家｜304 未改 `{diff_stats['not_modified_304']}`｜404 `{diff_stats['http_404']}`｜403 `{diff_stats['http_403']}`｜429 `{diff_stats['http_429']}`）",
        f"- **代理费**：`$0` ｜ **登录 Cookie**：`0` ｜ **PII 邮箱/电话剥离**：已启用",
        f"- **全库候选公司池**：`{total_tracked_cos:,}` 家（**已验通在招 `{total_active_cos:,}` 家**）",
        f"- **实时有效在招岗位总量**：**`{total_active:,}`** 条（远程 `{remote_cnt:,}` 条｜含原始薪资 `{sal_raw_cnt:,}` 条｜**USD 标准化薪资 `{sal_usd_cnt:,}` 条**）",
        f"- **本轮增量 Delta 事件**：新开 `+{diff_stats['opened']}` ｜ 重开 `+{diff_stats['reopened']}` ｜ 重发 `+{diff_stats['reposted']}` ｜ 下架 `-{diff_stats['closed']}` ｜ 调薪 `{diff_stats['salary_changed']}` ｜ 栈变化 `{diff_stats['stack_delta_jobs']}`",
        "",
        "## 1. 四大 ATS 平台实测连通分布",
        "| ATS 平台 | 有效在招公司数 | 在招岗位数 |",
        "| :--- | :-: | :-: |",
    ]
    for ats, c_cnt, j_cnt in by_ats:
        lines.append(f"| `{ats}` | {c_cnt:,} | {j_cnt:,} |")

    lines.extend([
        "",
        "## 2. 六大 Delta 决策字段覆盖概况",
        f"- `days_open >= 30`（我方实测疑似幽灵岗）：**`{ghost_obs_cnt:,}`** 条（注：首次扩量日实测起点为 0 天）",
        f"- `source_age_days >= 60`（ATS 源站 `published_at` 超过 60 天老岗）：**`{stale_src_cnt:,}`** 条",
        f"- `repost_count > 0`（关岗≥3天后重发/急招）：**`{repost_cnt:,}`** 条",
        f"- `salary_min_usd`（FX 折算年化 USD，含正则兜底）：**`{sal_usd_cnt:,}`** 条",
        f"- `tech_stack_delta`（较公司历史基线新引入技术栈）：**`{delta_stack_cnt:,}`** 条",
        f"- `intent_tags`（首位安全/合规推进/数据迁移/AI基建意图）：**`{intent_cnt:,}`** 条",
        "- `visa_sponsor_verified` 分布：" + " ｜ ".join(f"`{k}`: {v:,}" for k, v in visa_dist),
        "",
        "## 3. 核心追踪信号（AI / Agent / 现代基建）跨企业渗透排行",
        "| 重点信号 | 覆盖公司数 | 提及岗位数 |",
        "| :--- | :-: | :-: |",
        *focus_lines,
        "",
        "## 4. 全量技术栈信号排行 Top 22（按覆盖公司数 × 岗位数）",
        "| 技术栈 / AI 信号 | 覆盖公司数 | 提及岗位数 |",
        "| :--- | :-: | :-: |",
    ])
    for tech, jcnt in ranked_tech:
        lines.append(f"| `{tech}` | {len(tech_cos[tech])} | {jcnt:,} |")

    lines.extend([
        "",
        "## 5. 头部在招企业 Top 20",
        ", ".join([f"`{slug}` ({ats}: {cnt:,})" for ats, slug, cnt in top_companies]),
        "",
        "## 6. 公开透明高薪直投样本（年化折算 `USD >= 180K`）",
    ])
    for comp, ats, title, smin, smax, loc, sage in top_salary_samples:
        age_str = f" | 源站挂龄 {sage}d" if sage is not None else ""
        lines.append(
            f"- **`{comp}`** (`{ats}`) | {title} | `USD {int(smin):,}–{int(smax or smin):,}` | {loc}{age_str}"
        )

    lines.extend([
        "",
        "---",
        "*公开数据源署名：候选 ATS 名册综合自现有实测种子、YC-OSS 公开接口、SimplifyJobs 公开列表及 `storesignalhq/ats-job-boards`（CC BY 4.0）；全部职位数据直采自四大官方免登只读 JSON 端点，0 住宅代理、0 登录 Cookie、0 招聘官 PII、0 全文 JD 存储。*",
    ])

    BRIEF_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="ATS-Delta v2 zero-proxy batch harvester & delta engine")
    parser.add_argument("--db", type=Path, default=DB_PATH, help="Path to SQLite DB")
    parser.add_argument("--from-db", action="store_true", help="Load target companies from SQLite `companies` table")
    parser.add_argument("--max-companies", type=int, default=0, help="Max companies to poll in this batch (0 = all)")
    parser.add_argument("--ats", choices=["greenhouse", "ashby", "lever", "smartrecruiters"], help="Restrict to one ATS")
    parser.add_argument("--workers", type=int, default=12, help="Thread pool size (per-ATS semaphores still enforce polite limits)")
    parser.add_argument("--sr-max-pages", type=int, default=5, help="Max pages (100 jobs/page) for SmartRecruiters")
    parser.add_argument("--unpolled-only", action="store_true", help="Only poll companies with last_status=0")
    parser.add_argument("--no-stratify", action="store_true", help="Disable balanced round-robin ATS selection")
    parser.add_argument("--uk-sponsors-csv", type=Path, default=None, help="Optional official UK Licensed Sponsors CSV")
    parser.add_argument("--export-jsonl", nargs="?", const=str(BASE_DIR / "exports" / "active_jobs.jsonl"), help="Export active jobs JSONL")
    parser.add_argument("--export-events-jsonl", type=Path, default=None, help="Optional export recent job_events JSONL")
    parser.add_argument("--seed-only", action="store_true", help="Only insert/migrate seed companies without polling")
    args = parser.parse_args()

    t0 = time.time()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(args.db)
    init_and_migrate_db(conn)

    # Ensure seed list is present without clobbering existing metrics
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    for ats, slug in SEED_COMPANIES:
        conn.execute(
            """
            INSERT OR IGNORE INTO companies (ats, slug, region, last_status, active_jobs, opt_out, discovery_source, poll_tier, first_discovered_at)
            VALUES (?, ?, 'us', 0, 0, 0, 'seed_v1', 'probe', ?)
            """,
            (ats, slug, now),
        )
    conn.commit()

    # Optional official UK Sponsors CSV matching
    uk_set = load_uk_sponsors(args.uk_sponsors_csv)
    if uk_set:
        matched = 0
        for ats, slug, disp in conn.execute("SELECT ats, slug, display_name FROM companies").fetchall():
            if norm_company_name(disp or slug) in uk_set:
                conn.execute("UPDATE companies SET is_gov_sponsor=1 WHERE ats=? AND slug=?", (ats, slug))
                matched += 1
        conn.commit()
        print(f"[UK_SPONSORS] Matched {matched} companies against {len(uk_set)} official rows.")

    if args.seed_only:
        conn.close()
        print("SEED_MIGRATE_OK")
        return 0

    targets = select_companies(
        conn,
        from_db=args.from_db,
        max_companies=args.max_companies if args.max_companies > 0 else None,
        ats_filter=args.ats,
        unpolled_only=args.unpolled_only,
        stratify=not args.no_stratify,
    )
    print(f"[PLAN] Polling {len(targets)} companies (from_db={args.from_db}, workers={args.workers}, sr_max_pages={args.sr_max_pages})")

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(args.workers, 16))) as pool:
        futs = [
            pool.submit(
                poll_company,
                t["ats"],
                t["slug"],
                t.get("region", "us"),
                t.get("etag"),
                t.get("last_modified"),
                args.sr_max_pages,
                bool(t.get("is_gov_sponsor")),
            )
            for t in targets
        ]
        done = 0
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())
            done += 1
            if done % 50 == 0 or done == len(targets):
                ok_so_far = sum(1 for r in results if r["ok"])
                jobs_so_far = sum(len(r["jobs"]) for r in results if r["ok"])
                print(f"[PROGRESS] {done}/{len(targets)} elapsed={time.time()-t0:.1f}s ok={ok_so_far} batch_jobs={jobs_so_far:,}")

    diff_stats = sync_and_diff(conn, results)
    elapsed = time.time() - t0
    ok_cos = sum(1 for r in results if r["ok"])
    write_brief(conn, elapsed, len(targets), ok_cos, diff_stats)

    if args.export_jsonl:
        jobs_out = Path(args.export_jsonl)
        ev_out = args.export_events_jsonl or (jobs_out.parent / "job_events.jsonl")
        j_cnt, e_cnt = export_jsonl(conn, jobs_out, ev_out)
        print(f"[EXPORT] jobs_jsonl={jobs_out} ({j_cnt:,} rows) events_jsonl={ev_out} ({e_cnt:,} rows)")

    total_active = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active=1").fetchone()[0]
    total_active_cos = conn.execute("SELECT COUNT(*) FROM companies WHERE active_jobs > 0").fetchone()[0]
    total_sal_usd = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active=1 AND salary_min_usd IS NOT NULL").fetchone()[0]
    conn.close()

    print(
        f"ATS_DELTA_OK elapsed={elapsed:.1f}s polled={len(targets)} batch_ok={ok_cos} "
        f"total_active_companies={total_active_cos} active_jobs={total_active} "
        f"usd_salary_jobs={total_sal_usd} opened={diff_stats['opened']} reopened={diff_stats['reopened']} "
        f"reposted={diff_stats['reposted']} closed={diff_stats['closed']} "
        f"salary_changed={diff_stats['salary_changed']} stack_delta={diff_stats['stack_delta_jobs']} "
        f"304={diff_stats['not_modified_304']} 404={diff_stats['http_404']} 403={diff_stats['http_403']} 429={diff_stats['http_429']}"
    )
    print(f"DB={args.db}")
    print(f"BRIEF={BRIEF_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
