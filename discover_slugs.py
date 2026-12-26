#!/usr/bin/env python3
"""
discover_slugs.py — Zero-Proxy Multi-Source ATS Slug Discovery Pipeline (Pure Python Stdlib)

Public zero-proxy sources:
  1. YC-OSS Public API (https://yc-oss.github.io/api/companies/all.json)
     - Active & Public YC companies prioritized by team_size DESC
  2. SimplifyJobs Public Tech Listings JSON (New-Grad-Positions & Summer2026-Internships)
     - Verified live direct-ATS URLs across Greenhouse, Ashby, Lever, SmartRecruiters
  3. storesignalhq/ats-job-boards `boards.csv` (License: CC BY 4.0 — Attribution Required)
     - 31,000+ indexed direct ATS boards; cross-matched with YC-OSS domains/slugs first!
  4. Optional Common Crawl CDX API (`--with-cc`, dynamically resolves latest index via collinfo.json)
     - Note: CDX wildcard scans occasionally return HTTP 504; gracefully handled.

Safely migrates and writes into `ats_delta.sqlite3` `companies` table using non-destructive
INSERT OR IGNORE / metadata enrichment so existing verified active companies remain intact.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import datetime as dt
import io
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "ats_delta.sqlite3"
UA = "ATSDeltaIndex/1.0 (+https://kanyebow.com/optout; public-slug-discovery)"

SUPPORTED_ATS = {"greenhouse", "ashby", "lever", "smartrecruiters"}

SIMPLIFY_FEEDS: list[tuple[str, str]] = [
    ("simplify_newgrad", "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"),
    ("simplify_intern", "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/.github/scripts/listings.json"),
]

BOARDS_CSV_URL = "https://raw.githubusercontent.com/storesignalhq/ats-job-boards/main/boards.csv"
YC_OSS_URL = "https://yc-oss.github.io/api/companies/all.json"

CC_PATTERNS: list[tuple[str, str, str]] = [
    ("greenhouse", "us", "boards.greenhouse.io/*"),
    ("greenhouse", "us", "job-boards.greenhouse.io/*"),
    ("greenhouse", "eu", "job-boards.eu.greenhouse.io/*"),
    ("lever", "us", "jobs.lever.co/*"),
    ("lever", "eu", "jobs.eu.lever.co/*"),
    ("ashby", "us", "jobs.ashbyhq.com/*"),
    ("smartrecruiters", "us", "jobs.smartrecruiters.com/*"),
]

ATS_URL_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("greenhouse", "eu", re.compile(r"https?://(?:job-)?boards\.eu\.greenhouse\.io/([a-zA-Z0-9._-]+)", re.I)),
    ("greenhouse", "us", re.compile(r"https?://(?:job-)?boards\.greenhouse\.io/([a-zA-Z0-9._-]+)", re.I)),
    ("ashby", "us", re.compile(r"https?://jobs\.ashbyhq\.com/([a-zA-Z0-9._-]+)", re.I)),
    ("lever", "eu", re.compile(r"https?://jobs\.eu\.lever\.co/([a-zA-Z0-9._-]+)", re.I)),
    ("lever", "us", re.compile(r"https?://jobs\.lever\.co/([a-zA-Z0-9._-]+)", re.I)),
    ("smartrecruiters", "us", re.compile(r"https?://jobs\.smartrecruiters\.com/([a-zA-Z0-9._-]+)", re.I)),
]

INVALID_SLUGS: set[str] = {
    "embed", "api", "cdn", "assets", "static", "help", "support", "legal",
    "privacy", "terms", "blog", "about", "login", "robots.txt", "favicon.ico",
    "v0", "v1", "v2", "internal", "share", "app", "careers", "jobs", "postings",
    "apply", "search", "rss", "sitemap.xml", "widget", "widgets", "health",
    "status", "docs", "developer", "developers", "boards", "job_board", "job_app",
    "embeddable", "candidate", "candidates", "auth", "oauth", "sso", "webhooks",
    "admin", "account", "settings", "home", "index", "index.html", "en", "de", "fr",
}

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")


def http_get_text(url: str, timeout: int = 25) -> tuple[int, str, str | None]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json, text/csv, text/plain, */*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read().decode("utf-8", errors="ignore")
            return status, body, None
    except urllib.error.HTTPError as exc:
        return exc.code, "", f"HTTP {exc.code}"
    except Exception as exc:
        return 0, "", str(exc)[:140]


def clean_slug(raw: str, ats: str) -> str | None:
    s = urllib.parse.unquote(raw or "").strip()
    if not s:
        return None
    low = s.lower()
    if low in INVALID_SLUGS:
        return None
    if low.endswith((".js", ".css", ".png", ".jpg", ".svg", ".ico", ".xml", ".txt", ".pdf")):
        return None
    if low.isdigit() and len(low) <= 4:
        return None
    if not SLUG_RE.match(low):
        return None
    return s if ats == "smartrecruiters" else low


def ensure_companies_schema(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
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
        )
        """
    )
    existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
    migrations = [
        ("domain", "TEXT"),
        ("display_name", "TEXT"),
        ("discovery_source", "TEXT"),
        ("poll_tier", "TEXT DEFAULT 'probe'"),
        ("consec_404s", "INTEGER DEFAULT 0"),
        ("last_etag", "TEXT"),
        ("last_modified", "TEXT"),
        ("first_discovered_at", "TEXT"),
        ("is_gov_sponsor", "INTEGER DEFAULT 0"),
    ]
    for col, col_def in migrations:
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE companies ADD COLUMN {col} {col_def}")
    conn.execute(
        """
        UPDATE companies
        SET poll_tier = CASE WHEN active_jobs >= 50 THEN 'hot' WHEN active_jobs > 0 THEN 'warm' ELSE COALESCE(poll_tier, 'probe') END,
            discovery_source = COALESCE(discovery_source, 'seed_v1')
        WHERE discovery_source IS NULL OR poll_tier IS NULL
        """
    )
    conn.commit()


def fetch_yc_oss(max_companies: int = 1200, min_team_size: int = 15) -> tuple[dict[str, dict[str, str]], list[dict[str, str]]]:
    """Returns (slug_to_yc_meta, heuristic_candidates)."""
    status, body, err = http_get_text(YC_OSS_URL, timeout=25)
    if status != 200 or not body:
        print(f"[YC WARN] status={status} err={err}", file=sys.stderr)
        return {}, []
    try:
        data = json.loads(body)
    except Exception as exc:
        print(f"[YC WARN] json parse error: {exc}", file=sys.stderr)
        return {}, []

    active = [
        co for co in data
        if isinstance(co, dict) and co.get("status") in ("Active", "Public")
    ]
    yc_lookup: dict[str, dict[str, str]] = {}
    for co in active:
        name = str(co.get("name") or "")[:120]
        raw_slug = str(co.get("slug") or "").lower().strip()
        website = str(co.get("website") or "")
        domain = urllib.parse.urlparse(website).netloc.lower().removeprefix("www.")
        base = domain.split(".")[0] if domain else ""
        meta = {"name": name, "domain": domain}
        for tok in (raw_slug, base, re.sub(r"[^a-z0-9]", "", base)):
            if tok and len(tok) >= 3 and tok not in yc_lookup:
                yc_lookup[tok] = meta

    sized = [co for co in active if int(co.get("team_size") or 0) >= min_team_size]
    sized.sort(key=lambda c: int(c.get("team_size") or 0), reverse=True)
    candidates: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for co in sized[:max_companies]:
        name = str(co.get("name") or "")[:120]
        raw_slug = str(co.get("slug") or "").lower().strip()
        website = str(co.get("website") or "")
        domain = urllib.parse.urlparse(website).netloc.lower().removeprefix("www.")
        base = domain.split(".")[0] if domain else ""
        toks: list[str] = []
        for t in (raw_slug, base):
            t_clean = clean_slug(t, "greenhouse")
            if t_clean and t_clean not in toks:
                toks.append(t_clean)
        for t in toks[:1]:
            for ats in ("greenhouse", "ashby", "lever"):
                if (ats, t) in seen:
                    continue
                seen.add((ats, t))
                candidates.append(
                    {
                        "ats": ats,
                        "slug": t,
                        "region": "us",
                        "domain": domain,
                        "display_name": name,
                        "discovery_source": "yc_oss",
                        "priority_hint": "0",
                    }
                )
    print(f"[YC] total_active={len(active)} lookup_keys={len(yc_lookup)} heuristic_pairs={len(candidates)}")
    return yc_lookup, candidates


def discover_from_simplify() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for feed_name, url in SIMPLIFY_FEEDS:
        status, body, err = http_get_text(url, timeout=25)
        if status != 200 or not body:
            print(f"[SIMPLIFY WARN] {feed_name} status={status} err={err}", file=sys.stderr)
            continue
        try:
            listings = json.loads(body)
        except Exception as exc:
            print(f"[SIMPLIFY WARN] {feed_name} parse error: {exc}", file=sys.stderr)
            continue
        hits = 0
        for item in listings:
            if not isinstance(item, dict):
                continue
            job_url = str(item.get("url") or "")
            comp_name = str(item.get("company_name") or "")[:120]
            for ats, region, rx in ATS_URL_PATTERNS:
                m = rx.search(job_url)
                if m:
                    slug = clean_slug(m.group(1), ats)
                    if not slug:
                        break
                    key = (ats, slug.lower())
                    if key not in seen:
                        seen.add(key)
                        hits += 1
                        out.append(
                            {
                                "ats": ats,
                                "slug": slug,
                                "region": region,
                                "domain": "",
                                "display_name": comp_name,
                                "discovery_source": f"simplifyjobs:{feed_name}",
                                "priority_hint": "100",
                            }
                        )
                    break
        print(f"[SIMPLIFY] {feed_name:18s}: listings={len(listings):6d} -> +{hits:4d} unique live ATS slugs")
    return out


def discover_from_boards_csv(
    yc_lookup: dict[str, dict[str, str]],
    max_boards: int = 2500,
    min_open_jobs: int = 10,
) -> list[dict[str, str]]:
    """Loads storesignalhq/ats-job-boards (CC BY 4.0)."""
    status, body, err = http_get_text(BOARDS_CSV_URL, timeout=30)
    if status != 200 or not body:
        print(f"[BOARDS_CSV WARN] status={status} err={err}", file=sys.stderr)
        return []

    yc_matched: list[dict[str, str]] = []
    general: list[tuple[int, dict[str, str]]] = []
    reader = csv.DictReader(io.StringIO(body))
    total_rows = 0
    for row in reader:
        total_rows += 1
        ats = (row.get("ats") or "").strip().lower()
        if ats not in SUPPORTED_ATS:
            continue
        raw_slug = (row.get("slug") or "").strip()
        slug = clean_slug(raw_slug, ats)
        if not slug:
            continue
        try:
            open_jobs = int(float(row.get("open_jobs") or 0))
        except ValueError:
            open_jobs = 0
        if open_jobs < min_open_jobs:
            continue
        board_url = (row.get("board_url") or "").lower()
        region = "eu" if (".eu.lever.co" in board_url or ".eu.greenhouse.io" in board_url) else "us"
        comp_name = (row.get("company_name") or "").strip()[:120]
        yc_meta = yc_lookup.get(slug.lower())
        if yc_meta:
            yc_matched.append(
                {
                    "ats": ats,
                    "slug": slug,
                    "region": region,
                    "domain": yc_meta["domain"],
                    "display_name": comp_name or yc_meta["name"],
                    "discovery_source": "yc_oss+storesignalhq_ccby4",
                    "priority_hint": str(open_jobs),
                }
            )
        else:
            general.append(
                (
                    open_jobs,
                    {
                        "ats": ats,
                        "slug": slug,
                        "region": region,
                        "domain": "",
                        "display_name": comp_name,
                        "discovery_source": "storesignalhq_ccby4",
                        "priority_hint": str(open_jobs),
                    },
                )
            )

    # Sort general boards by open_jobs DESC with balanced per-ATS caps so all 4 ATS platforms scale together
    general.sort(key=lambda x: x[0], reverse=True)
    buckets: dict[str, list[dict[str, str]]] = {"greenhouse": [], "ashby": [], "lever": [], "smartrecruiters": []}
    for _, item in general:
        buckets[item["ats"]].append(item)

    selected_general: list[dict[str, str]] = []
    idx = 0
    order = ["greenhouse", "ashby", "lever", "smartrecruiters"]
    while len(selected_general) < max_boards:
        progressed = False
        for a in order:
            b = buckets[a]
            if idx < len(b):
                selected_general.append(b[idx])
                progressed = True
                if len(selected_general) >= max_boards:
                    break
        if not progressed:
            break
        idx += 1

    print(
        f"[BOARDS_CSV CC-BY-4.0] total_rows={total_rows:,} yc_matched={len(yc_matched):,} "
        f"stratified_general={len(selected_general):,} (gh_pool={len(buckets['greenhouse']):,}, "
        f"ashby_pool={len(buckets['ashby']):,}, lever_pool={len(buckets['lever']):,}, sr_pool={len(buckets['smartrecruiters']):,})"
    )
    return yc_matched + selected_general


def discover_from_common_crawl(per_pattern_limit: int = 1000, timeout: int = 15) -> list[dict[str, str]]:
    status, body, err = http_get_text("https://index.commoncrawl.org/collinfo.json", timeout=15)
    if status != 200 or not body:
        print(f"[CC WARN] collinfo failed status={status} err={err}", file=sys.stderr)
        return []
    try:
        idx_info = json.loads(body)[0]
        idx_id, cdx_api = str(idx_info["id"]), str(idx_info["cdx-api"])
    except Exception as exc:
        print(f"[CC WARN] collinfo parse error: {exc}", file=sys.stderr)
        return []

    print(f"[CC] Probing latest index {idx_id} ({cdx_api})")
    out: list[dict[str, str]] = []

    def fetch_one(ats: str, region: str, pattern: str) -> list[dict[str, str]]:
        params = urllib.parse.urlencode(
            {"url": pattern, "output": "json", "fl": "url", "filter": "status:200", "limit": str(per_pattern_limit)}
        )
        st, txt, e = http_get_text(f"{cdx_api}?{params}", timeout=timeout)
        if st != 200 or not txt:
            print(f"[CC SKIP] {ats}:{pattern} status={st} err={e}", file=sys.stderr)
            return []
        found: list[dict[str, str]] = []
        seen: set[str] = set()
        for line in txt.splitlines():
            try:
                rec = json.loads(line)
                u = str(rec.get("url") or "")
                parsed = urllib.parse.urlparse(u)
                parts = [p for p in parsed.path.split("/") if p]
                if not parts:
                    continue
                slug = clean_slug(parts[0], ats)
                if slug and slug.lower() not in seen:
                    seen.add(slug.lower())
                    found.append(
                        {
                            "ats": ats,
                            "slug": slug,
                            "region": region,
                            "domain": "",
                            "display_name": "",
                            "discovery_source": f"commoncrawl:{idx_id}",
                            "priority_hint": "0",
                        }
                    )
            except json.JSONDecodeError:
                continue
        return found

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(fetch_one, a, r, p) for a, r, p in CC_PATTERNS]
        for fut in concurrent.futures.as_completed(futs):
            out.extend(fut.result())
    print(f"[CC] Collected {len(out)} slugs from {idx_id}")
    return out


def upsert_candidates(conn: sqlite3.Connection, candidates: list[dict[str, str]]) -> dict[str, int]:
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    existing_lower = {
        (ats, slug.lower()): (slug, src or "")
        for ats, slug, src in conn.execute("SELECT ats, slug, discovery_source FROM companies").fetchall()
    }
    inserted = 0
    enriched = 0
    for c in candidates:
        ats = c["ats"]
        slug = c["slug"]
        lk = (ats, slug.lower())
        if lk in existing_lower:
            real_slug, old_src = existing_lower[lk]
            if c["domain"] or c["display_name"]:
                conn.execute(
                    """
                    UPDATE companies
                    SET domain = COALESCE(NULLIF(domain, ''), ?),
                        display_name = COALESCE(NULLIF(display_name, ''), ?)
                    WHERE ats = ? AND slug = ?
                    """,
                    (c["domain"], c["display_name"], ats, real_slug),
                )
                enriched += 1
            # Upgrade discovery_source label from generic yc_oss heuristic to verified source when matched
            if old_src == "yc_oss" and c["discovery_source"] != "yc_oss":
                conn.execute(
                    "UPDATE companies SET discovery_source = ? WHERE ats = ? AND slug = ?",
                    (c["discovery_source"], ats, real_slug),
                )
                existing_lower[lk] = (real_slug, c["discovery_source"])
            continue
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO companies
                (ats, slug, region, last_status, active_jobs, last_polled_at, opt_out,
                 domain, display_name, discovery_source, poll_tier, consec_404s, first_discovered_at)
            VALUES (?, ?, ?, 0, 0, NULL, 0, ?, ?, ?, 'probe', 0, ?)
            """,
            (ats, slug, c["region"], c["domain"], c["display_name"], c["discovery_source"], now),
        )
        if cur.rowcount > 0:
            inserted += 1
            existing_lower[lk] = (slug, c["discovery_source"])
    conn.commit()
    return {"inserted": inserted, "enriched": enriched}


def main() -> int:
    parser = argparse.ArgumentParser(description="Zero-proxy ATS slug discovery (YC-OSS + SimplifyJobs + storesignalhq CC-BY-4.0 + optional Common Crawl)")
    parser.add_argument("--db", type=Path, default=DB_PATH, help="Path to SQLite DB")
    parser.add_argument("--yc-max", type=int, default=300, help="Max top Active/Public YC companies for heuristic fallback")
    parser.add_argument("--yc-min-team", type=int, default=20, help="Min YC team_size for heuristic fallback")
    parser.add_argument("--boards-max", type=int, default=2000, help="Max general boards from storesignalhq/ats-job-boards (CC BY 4.0)")
    parser.add_argument("--min-open-jobs", type=int, default=10, help="Min open_jobs filter on boards.csv")
    parser.add_argument("--with-cc", action="store_true", help="Also probe Common Crawl CDX API (may return 504 on wildcard scans)")
    parser.add_argument("--skip-yc", action="store_true")
    parser.add_argument("--skip-simplify", action="store_true")
    parser.add_argument("--skip-boards-csv", action="store_true")
    args = parser.parse_args()

    t0 = time.time()
    all_candidates: list[dict[str, str]] = []
    yc_lookup: dict[str, dict[str, str]] = {}

    if not args.skip_yc:
        yc_lookup, yc_heur = fetch_yc_oss(max_companies=args.yc_max, min_team_size=args.yc_min_team)
    else:
        yc_heur = []

    if not args.skip_simplify:
        all_candidates.extend(discover_from_simplify())

    if not args.skip_boards_csv:
        all_candidates.extend(
            discover_from_boards_csv(yc_lookup, max_boards=args.boards_max, min_open_jobs=args.min_open_jobs)
        )

    if args.with_cc:
        all_candidates.extend(discover_from_common_crawl())

    # Heuristic YC guesses go last so verified SimplifyJobs / boards.csv entries claim source first
    all_candidates.extend(yc_heur)

    conn = sqlite3.connect(args.db)
    ensure_companies_schema(conn)
    stats = upsert_candidates(conn, all_candidates)

    totals = conn.execute(
        """
        SELECT ats,
               COUNT(*) AS total,
               SUM(CASE WHEN active_jobs > 0 THEN 1 ELSE 0 END) AS verified_active,
               SUM(CASE WHEN discovery_source LIKE 'simplify%' THEN 1 ELSE 0 END) AS from_simplify,
               SUM(CASE WHEN discovery_source LIKE '%storesignalhq%' THEN 1 ELSE 0 END) AS from_boards,
               SUM(CASE WHEN discovery_source = 'yc_oss' THEN 1 ELSE 0 END) AS from_yc_heur
        FROM companies
        GROUP BY ats
        ORDER BY total DESC
        """
    ).fetchall()
    grand_total = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    grand_active = conn.execute("SELECT COUNT(*) FROM companies WHERE active_jobs > 0").fetchone()[0]
    conn.close()

    elapsed = time.time() - t0
    print(
        f"DISCOVER_OK elapsed={elapsed:.1f}s candidates_seen={len(all_candidates):,} "
        f"inserted={stats['inserted']:,} enriched={stats['enriched']:,} "
        f"db_total_companies={grand_total:,} db_verified_active={grand_active:,}"
    )
    for ats, tot, act, fsim, fbd, fyc in totals:
        print(
            f"  - {ats:15s}: total={tot:5d} verified_active={act or 0:4d} "
            f"simplify={fsim or 0:4d} boards_ccby4={fbd or 0:5d} yc_heur={fyc or 0:4d}"
        )
    print("ATTRIBUTION: storesignalhq/ats-job-boards (CC BY 4.0) | YC-OSS public API | SimplifyJobs public JSON")
    return 0 if grand_total >= 500 else 1


if __name__ == "__main__":
    raise SystemExit(main())
