#!/usr/bin/env python3
"""
server.py — Zero-Dependency Apify Standby Streamable HTTP MCP Server for ATS-Delta

Pure Python 3.12 standard library (ThreadingHTTPServer + SQLite WAL/FTS5).
Implements:
  - Apify Standby readiness probe: GET / (with x-apify-container-server-readiness-probe) & GET /health
  - Streamable HTTP MCP JSON-RPC 2.0: POST /mcp (and POST / fallback for Standby root clients)
  - 5 budget-capped MCP tools (max 25 rows/call):
      1. search_ats_jobs
      2. get_tech_stack_ranking
      3. get_company_hiring_pulse
      4. get_recent_delta_events
      5. sync_company_ats_live (on-demand live fetch from Greenhouse / Ashby / Lever / SmartRecruiters)
  - Best-effort Apify Pay-Per-Event (PPE) charging hook (cleanly no-ops offline, never leaks secrets)
"""

from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import ats_delta_engine as engine

BASE_DIR = Path(__file__).resolve().parent
SERVER_INFO = {
    "name": "ats-delta-mcp",
    "version": "1.0.0",
}
SUPPORTED_PROTOCOL_VERSIONS = {"2025-03-26", "2024-11-05"}
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB safety cap

VALID_ATS_PLATFORMS = ("greenhouse", "ashby", "lever", "smartrecruiters")
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")

_DB_WRITE_LOCK = threading.Lock()
_DEFAULT_LIMIT = 10

TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_ats_jobs",
        "description": (
            "Search live public direct-hire ATS jobs across Greenhouse, Ashby, Lever, and SmartRecruiters "
            "using SQLite FTS5 with optional company, ATS platform, tech_stack, remote_only, and annualized "
            "USD min_salary filters (hard-capped at 25 rows/call)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "FTS5 keyword query (e.g. 'mcp OR agent', 'rust', 'staff security engineer')",
                },
                "company": {
                    "type": "string",
                    "description": "Optional company ATS slug filter (e.g. 'anthropic', 'stripe', 'linear')",
                },
                "ats": {
                    "type": "string",
                    "enum": ["greenhouse", "ashby", "lever", "smartrecruiters"],
                    "description": "Optional ATS platform filter",
                },
                "tech_stack": {
                    "type": "string",
                    "description": "Optional single tech signal filter (e.g. 'mcp', 'rust', 'snowflake', 'cuda')",
                },
                "remote_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Return only remote-eligible roles",
                },
                "min_salary": {
                    "type": "number",
                    "description": "Minimum transparent base salary (annualized USD when normalized, else raw salary_min)",
                },
                "limit": {
                    "type": "integer",
                    "default": 10,
                    "minimum": 1,
                    "maximum": 25,
                },
            },
        },
    },
    {
        "name": "get_tech_stack_ranking",
        "description": (
            "Aggregate real hiring demand by technology and AI stack across tracked companies "
            "(returns distinct employer breadth and active role counts)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "top_n": {
                    "type": "integer",
                    "default": 15,
                    "minimum": 1,
                    "maximum": 35,
                },
                "ats": {
                    "type": "string",
                    "enum": ["greenhouse", "ashby", "lever", "smartrecruiters"],
                    "description": "Optional ATS platform filter",
                },
            },
        },
    },
    {
        "name": "get_company_hiring_pulse",
        "description": (
            "Get live hiring pulse for a company slug: active job count, remote share, salary transparency count, "
            "median annualized USD pay, visa sponsorship signals, B2B intent tags, top tech signals, and sample roles."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "company": {
                    "type": "string",
                    "description": "Company ATS slug (e.g. 'anthropic', 'stripe', 'openai', 'linear')",
                },
            },
            "required": ["company"],
        },
    },
    {
        "name": "get_recent_delta_events",
        "description": (
            "Fetch recent job Delta events (opened, reopened, reposted, closed, salary_change) to spot "
            "urgent backfills, hiring surges, and B2B buying intent."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_type": {
                    "type": "string",
                    "enum": ["opened", "reopened", "reposted", "closed", "salary_change"],
                },
                "company": {
                    "type": "string",
                    "description": "Optional company ATS slug filter",
                },
                "limit": {
                    "type": "integer",
                    "default": 15,
                    "minimum": 1,
                    "maximum": 25,
                },
            },
        },
    },
    {
        "name": "sync_company_ats_live",
        "description": (
            "Fetch a company's public ATS job board live (zero proxies, zero login) from Greenhouse, Ashby, "
            "Lever, or SmartRecruiters, persist all jobs into SQLite with 6-field Delta diffing, and return "
            "live counts and sample roles. Works immediately even on a cold Standby container."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "company": {
                    "type": "string",
                    "description": "Company ATS board slug (e.g. 'anthropic', 'stripe', 'linear', 'palantir', 'Visa')",
                },
                "ats": {
                    "type": "string",
                    "enum": ["auto", "greenhouse", "ashby", "lever", "smartrecruiters"],
                    "default": "auto",
                    "description": "ATS provider or 'auto' to auto-detect across all 4 public ATS APIs",
                },
                "region": {
                    "type": "string",
                    "enum": ["us", "eu"],
                    "default": "us",
                    "description": "Regional endpoint hint for Greenhouse/Lever (default 'us')",
                },
                "sr_max_pages": {
                    "type": "integer",
                    "default": 2,
                    "minimum": 1,
                    "maximum": 5,
                    "description": "Max pages (100 jobs/page) when syncing SmartRecruiters boards",
                },
            },
            "required": ["company"],
        },
    },
]

TOOL_PPE_EVENTS: dict[str, str] = {
    "search_ats_jobs": "tool-call",
    "get_tech_stack_ranking": "tool-call",
    "get_company_hiring_pulse": "tool-call",
    "get_recent_delta_events": "tool-call",
    "sync_company_ats_live": "live-company-sync",
}


def get_db_path() -> Path:
    raw = os.environ.get("ATS_DELTA_DB")
    if raw:
        return Path(raw).expanduser().resolve()
    return (BASE_DIR / "data" / "ats_delta.sqlite3").resolve()


def ensure_db_initialized(db_path: Path | None = None) -> Path:
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _DB_WRITE_LOCK:
        conn = sqlite3.connect(path, timeout=15.0)
        try:
            conn.execute("PRAGMA busy_timeout=10000;")
            engine.init_and_migrate_db(conn)
        finally:
            conn.close()
    return path


def open_db(readonly: bool = True, db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or get_db_path()
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=15.0)
    else:
        conn = sqlite3.connect(path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000;")
    return conn


def get_db_stats() -> dict[str, int]:
    path = get_db_path()
    if not path.exists():
        return {"tracked_companies": 0, "active_companies": 0, "active_jobs": 0, "delta_events": 0}
    conn = open_db(readonly=True, db_path=path)
    try:
        tracked = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        active_cos = conn.execute("SELECT COUNT(*) FROM companies WHERE active_jobs > 0").fetchone()[0]
        active_jobs = conn.execute("SELECT COUNT(*) FROM jobs WHERE is_active = 1").fetchone()[0]
        events = conn.execute("SELECT COUNT(*) FROM job_events").fetchone()[0]
        return {
            "tracked_companies": int(tracked),
            "active_companies": int(active_cos),
            "active_jobs": int(active_jobs),
            "delta_events": int(events),
        }
    finally:
        conn.close()


def is_ppe_configured() -> bool:
    token = (os.environ.get("APIFY_TOKEN") or "").strip()
    run_id = (os.environ.get("ACTOR_RUN_ID") or os.environ.get("APIFY_ACTOR_RUN_ID") or "").strip()
    return bool(token and run_id)


def charge_apify_event(
    event_name: str,
    count: int = 1,
    request_id: str | None = None,
) -> dict[str, Any]:
    """
    Best-effort Apify Pay-Per-Event (PPE) charge hook.
    Cleanly no-ops when APIFY_TOKEN or ACTOR_RUN_ID is absent (local offline mode).
    Never logs or returns APIFY_TOKEN.
    """
    token = (os.environ.get("APIFY_TOKEN") or "").strip()
    run_id = (os.environ.get("ACTOR_RUN_ID") or os.environ.get("APIFY_ACTOR_RUN_ID") or "").strip()
    if not token or not run_id:
        return {"charged": False, "mode": "local_noop", "eventName": event_name}

    base_url = (os.environ.get("APIFY_API_BASE_URL") or "https://api.apify.com").strip().rstrip("/")
    url = f"{base_url}/v2/actor-runs/{urllib.parse.quote(run_id, safe='')}/charge"
    payload: dict[str, Any] = {
        "eventName": event_name,
        "count": max(1, int(count)),
    }
    if request_id:
        payload["requestId"] = request_id.strip()

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": str(uuid.uuid4()),
            "User-Agent": f"{SERVER_INFO['name']}/{SERVER_INFO['version']}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            status = getattr(resp, "status", 200)
            return {"charged": 200 <= status < 300, "status": status, "eventName": event_name}
    except urllib.error.HTTPError as exc:
        sys.stderr.write(f"[PPE] Charge HTTP error status={exc.code} event={event_name}\n")
        return {"charged": False, "status": exc.code, "eventName": event_name}
    except Exception as exc:
        sys.stderr.write(f"[PPE] Charge skipped ({type(exc).__name__}) event={event_name}\n")
        return {"charged": False, "error": type(exc).__name__, "eventName": event_name}


def _quote_fts5_phrase(raw: str) -> str:
    cleaned = raw.replace('"', ' ').strip()
    return f'"{cleaned}"' if cleaned else '""'


def _run_search_ats_jobs(args: dict[str, Any]) -> dict[str, Any]:
    limit = max(1, min(int(args.get("limit") or _DEFAULT_LIMIT), 25))
    query_str = str(args.get("query") or "").strip()
    company = str(args.get("company") or "").strip()
    ats = str(args.get("ats") or "").strip().lower()
    tech_stack = str(args.get("tech_stack") or "").strip().lower()
    remote_only = bool(args.get("remote_only"))
    min_salary = args.get("min_salary")

    if ats and ats not in VALID_ATS_PLATFORMS:
        return {"error": f"Invalid ats '{ats}'. Must be one of: {', '.join(VALID_ATS_PLATFORMS)}."}

    def execute_query(fts_expr: str | None) -> list[dict[str, Any]]:
        where = ["j.is_active = 1"]
        params: list[Any] = []
        join_fts = ""
        if fts_expr:
            join_fts = "JOIN jobs_fts f ON f.rowid = j.rowid"
            where.append("jobs_fts MATCH ?")
            params.append(fts_expr)
        if company:
            where.append("lower(j.company) = lower(?)")
            params.append(company)
        if ats:
            where.append("lower(j.ats) = ?")
            params.append(ats)
        if tech_stack:
            where.append("',' || lower(COALESCE(j.tech_signals, '')) || ',' LIKE ?")
            params.append(f"%,{tech_stack},%")
        if remote_only:
            where.append("j.is_remote = 1")
        if min_salary is not None and min_salary != "":
            where.append("COALESCE(j.salary_min_usd, j.salary_min) >= ?")
            params.append(float(min_salary))

        sql = f"""
            SELECT j.ats, j.company, j.title, j.department, j.location, j.is_remote,
                   j.remote_scope, j.visa_flag, j.visa_sponsor_verified,
                   j.salary_min, j.salary_max, j.salary_currency,
                   j.salary_min_usd, j.salary_max_usd, j.salary_band_delta,
                   j.days_open, j.repost_count, j.tech_signals, j.tech_stack_delta,
                   j.intent_tags, j.published_at, j.job_url
            FROM jobs j {join_fts}
            WHERE {' AND '.join(where)}
            ORDER BY j.published_at DESC, j.last_seen_at DESC
            LIMIT ?
        """
        params.append(limit)
        conn = open_db(readonly=True)
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    try:
        rows = execute_query(query_str or None)
    except sqlite3.OperationalError:
        if not query_str:
            raise
        rows = execute_query(_quote_fts5_phrase(query_str))
    return {"count": len(rows), "limit": limit, "jobs": rows}


def _run_get_tech_stack_ranking(args: dict[str, Any]) -> dict[str, Any]:
    top_n = max(1, min(int(args.get("top_n") or 15), 35))
    ats = str(args.get("ats") or "").strip().lower()
    if ats and ats not in VALID_ATS_PLATFORMS:
        return {"error": f"Invalid ats '{ats}'. Must be one of: {', '.join(VALID_ATS_PLATFORMS)}."}

    where = ["is_active = 1", "tech_signals IS NOT NULL", "tech_signals != ''"]
    params: list[Any] = []
    if ats:
        where.append("lower(ats) = ?")
        params.append(ats)

    conn = open_db(readonly=True)
    try:
        jobs_cnt: dict[str, int] = {}
        cos_set: dict[str, set[str]] = {}
        total_jobs = 0
        all_cos: set[str] = set()
        for r in conn.execute(
            f"SELECT company, tech_signals FROM jobs WHERE {' AND '.join(where)}",
            params,
        ):
            total_jobs += 1
            all_cos.add(r["company"])
            for s in r["tech_signals"].split(","):
                if not s:
                    continue
                jobs_cnt[s] = jobs_cnt.get(s, 0) + 1
                cos_set.setdefault(s, set()).add(r["company"])
        ranked = sorted(jobs_cnt.items(), key=lambda x: (len(cos_set[x[0]]), x[1]), reverse=True)[:top_n]
        return {
            "total_active_jobs_with_signals": total_jobs,
            "total_active_companies": len(all_cos),
            "ranking": [
                {"tech": k, "companies": len(cos_set[k]), "active_jobs": v}
                for k, v in ranked
            ],
        }
    finally:
        conn.close()


def _run_get_company_hiring_pulse(args: dict[str, Any]) -> dict[str, Any]:
    comp = str(args.get("company") or "").strip().lower()
    if not comp:
        return {"error": "Missing required argument 'company'."}

    conn = open_db(readonly=True)
    try:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE is_active = 1 AND lower(company) = ? ORDER BY published_at DESC",
            (comp,),
        ).fetchall()
        if not rows:
            return {
                "company": comp,
                "active_jobs": 0,
                "note": (
                    "No active jobs currently cached for this slug. Call sync_company_ats_live "
                    f"with company='{comp}' to fetch its live public ATS board on demand."
                ),
            }

        tech_freq: dict[str, int] = {}
        intent_freq: dict[str, int] = {}
        usd_mids: list[float] = []
        for r in rows:
            for s in (r["tech_signals"] or "").split(","):
                if s:
                    tech_freq[s] = tech_freq.get(s, 0) + 1
            for tag in (r["intent_tags"] or "").split(","):
                if tag:
                    intent_freq[tag] = intent_freq.get(tag, 0) + 1
            smin = r["salary_min_usd"]
            smax = r["salary_max_usd"]
            if smin is not None:
                usd_mids.append((float(smin) + float(smax or smin)) / 2.0)

        top_tech = sorted(tech_freq.items(), key=lambda x: x[1], reverse=True)[:10]
        top_intent = sorted(intent_freq.items(), key=lambda x: x[1], reverse=True)[:6]
        remote_jobs = sum(1 for r in rows if r["is_remote"] == 1)
        sal_jobs = sum(1 for r in rows if r["salary_min"] is not None or r["salary_min_usd"] is not None)
        visa_jobs = sum(1 for r in rows if r["visa_flag"] == 1)
        ghost_jobs = sum(1 for r in rows if r["is_ghost_risk"] == 1)

        return {
            "company": comp,
            "ats": rows[0]["ats"],
            "active_jobs": len(rows),
            "remote_jobs": remote_jobs,
            "remote_share": round(remote_jobs / len(rows), 3),
            "salary_transparent_jobs": sal_jobs,
            "median_usd_salary": round(statistics.median(usd_mids), 2) if usd_mids else None,
            "visa_signal_jobs": visa_jobs,
            "ghost_risk_jobs": ghost_jobs,
            "top_tech_signals": [{"tech": k, "jobs": v} for k, v in top_tech],
            "intent_signals": [{"intent": k, "jobs": v} for k, v in top_intent],
            "sample_roles": [
                {
                    "title": r["title"],
                    "department": r["department"],
                    "location": r["location"],
                    "is_remote": bool(r["is_remote"]),
                    "salary_min_usd": r["salary_min_usd"],
                    "salary_max_usd": r["salary_max_usd"],
                    "url": r["job_url"],
                }
                for r in rows[:8]
            ],
        }
    finally:
        conn.close()


def _run_get_recent_delta_events(args: dict[str, Any]) -> dict[str, Any]:
    limit = max(1, min(int(args.get("limit") or 15), 25))
    event_type = str(args.get("event_type") or "").strip()
    company = str(args.get("company") or "").strip()

    allowed_types = {"opened", "reopened", "reposted", "closed", "salary_change"}
    if event_type and event_type not in allowed_types:
        return {"error": f"Invalid event_type '{event_type}'. Allowed: {', '.join(sorted(allowed_types))}."}

    where = ["1=1"]
    params: list[Any] = []
    if event_type:
        where.append("event_type = ?")
        params.append(event_type)
    if company:
        where.append("lower(company) = lower(?)")
        params.append(company)

    conn = open_db(readonly=True)
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT event_ts, event_type, ats, company, job_id, title, detail,
                       days_open, repost_count, salary_band_delta, tech_stack_delta, visa_sponsor_verified
                FROM job_events
                WHERE {' AND '.join(where)}
                ORDER BY id DESC
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()
        ]
        return {"count": len(rows), "events": rows}
    finally:
        conn.close()


def _run_sync_company_ats_live(args: dict[str, Any]) -> dict[str, Any]:
    slug = str(args.get("company") or args.get("slug") or "").strip()
    if not slug:
        return {"error": "Missing required argument 'company' (ATS board slug)."}
    if not SLUG_RE.fullmatch(slug):
        return {
            "error": (
                f"Invalid company slug '{slug}'. Must match [A-Za-z0-9][A-Za-z0-9._-]{{0,99}} "
                "(e.g. 'anthropic', 'stripe', 'linear', 'palantir', 'Visa')."
            )
        }

    ats_req = str(args.get("ats") or "auto").strip().lower()
    if ats_req != "auto" and ats_req not in VALID_ATS_PLATFORMS:
        return {"error": f"Invalid ats '{ats_req}'. Use 'auto' or one of: {', '.join(VALID_ATS_PLATFORMS)}."}

    region = str(args.get("region") or "us").strip().lower()
    if region not in ("us", "eu"):
        region = "us"
    sr_max_pages = max(1, min(int(args.get("sr_max_pages") or 2), 5))

    # Look up any existing metadata (known ATS, ETag, Last-Modified, gov sponsor flag)
    cached_meta: dict[str, tuple[str, str | None, str | None, bool]] = {}
    conn_ro = open_db(readonly=True)
    try:
        for r in conn_ro.execute(
            "SELECT ats, region, last_etag, last_modified, COALESCE(is_gov_sponsor, 0) "
            "FROM companies WHERE lower(slug) = lower(?)",
            (slug,),
        ).fetchall():
            cached_meta[r["ats"]] = (
                r["region"] or region,
                r["last_etag"],
                r["last_modified"],
                bool(r[4]),
            )
    finally:
        conn_ro.close()

    if ats_req != "auto":
        candidates = [ats_req]
    else:
        known = [a for a in VALID_ATS_PLATFORMS if a in cached_meta]
        remaining = [a for a in VALID_ATS_PLATFORMS if a not in cached_meta]
        candidates = known + remaining

    chosen: dict[str, Any] | None = None
    attempts: list[dict[str, Any]] = []
    for candidate_ats in candidates:
        c_region, etag, lm, is_gov = cached_meta.get(candidate_ats, (region, None, None, False))
        res = engine.poll_company(
            candidate_ats,
            slug,
            region=c_region,
            etag=etag,
            last_modified=lm,
            sr_max_pages=sr_max_pages,
            is_gov_sponsor=is_gov,
        )
        attempts.append({
            "ats": candidate_ats,
            "status": res["status"],
            "jobs": len(res["jobs"]),
            "elapsed_ms": res["elapsed_ms"],
            "error": res["error"],
        })
        if res["ok"] or res["not_modified"]:
            chosen = res
            break
        if chosen is None:
            chosen = res

    assert chosen is not None
    if not chosen["ok"] and not chosen["not_modified"]:
        return {
            "error": (
                f"Could not fetch a live public ATS board for slug '{slug}' "
                f"(last status={chosen['status']}, detail={chosen['error']})."
            ),
            "company": slug,
            "attempts": attempts,
        }

    with _DB_WRITE_LOCK:
        conn_rw = open_db(readonly=False)
        try:
            diff_stats = engine.sync_and_diff(conn_rw, [chosen])
            active_in_db = conn_rw.execute(
                "SELECT COUNT(*) FROM jobs WHERE is_active = 1 AND ats = ? AND lower(company) = lower(?)",
                (chosen["ats"], slug),
            ).fetchone()[0]
        finally:
            conn_rw.close()

    sample_roles = [
        {
            "title": j["title"],
            "department": j["department"],
            "location": j["location"],
            "is_remote": bool(j["is_remote"]),
            "salary_min_usd": j["salary_min_usd"],
            "salary_max_usd": j["salary_max_usd"],
            "tech_signals": j["tech_signals"],
            "url": j["job_url"],
        }
        for j in chosen["jobs"][:5]
    ]
    return {
        "ok": True,
        "not_modified": bool(chosen["not_modified"]),
        "ats": chosen["ats"],
        "company": slug,
        "region": chosen["region"],
        "http_status": chosen["status"],
        "jobs_fetched": len(chosen["jobs"]),
        "active_jobs_in_db": int(active_in_db),
        "elapsed_ms": chosen["elapsed_ms"],
        "diff_stats": diff_stats,
        "sample_roles": sample_roles,
    }


def handle_tool(name: str, args: dict[str, Any] | None) -> dict[str, Any]:
    ensure_db_initialized()
    safe_args = args if isinstance(args, dict) else {}
    try:
        if name == "search_ats_jobs":
            return _run_search_ats_jobs(safe_args)
        if name == "get_tech_stack_ranking":
            return _run_get_tech_stack_ranking(safe_args)
        if name == "get_company_hiring_pulse":
            return _run_get_company_hiring_pulse(safe_args)
        if name == "get_recent_delta_events":
            return _run_get_recent_delta_events(safe_args)
        if name == "sync_company_ats_live":
            return _run_sync_company_ats_live(safe_args)
        return {"error": f"Unknown tool: {name}"}
    except Exception as exc:
        return {"error": f"Tool '{name}' failed: {type(exc).__name__}: {exc}"}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def dispatch_jsonrpc(
    req: Any,
    actor_request_id: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """
    Process a single JSON-RPC 2.0 message.
    Returns (response_dict_or_None_for_notification, optional_new_session_id).
    """
    if not isinstance(req, dict):
        return _jsonrpc_error(None, -32600, "Invalid Request: expected JSON object."), None

    req_id = req.get("id")
    method = req.get("method")
    if not isinstance(method, str) or not method:
        return _jsonrpc_error(req_id, -32600, "Invalid Request: missing method."), None

    # Notifications have no 'id'
    if method == "notifications/initialized" or (method.startswith("notifications/") and req_id is None):
        return None, None

    if method == "initialize":
        params = req.get("params") or {}
        client_ver = str(params.get("protocolVersion") or "")
        proto = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
        session_id = str(uuid.uuid4())
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": (
                    "ATS-Delta MCP provides live zero-proxy hiring, annualized USD salary, and tech-stack "
                    "intelligence across Greenhouse, Ashby, Lever, and SmartRecruiters. If a company is not "
                    "yet cached locally, call sync_company_ats_live first."
                ),
            },
        }, session_id

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, None

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}, None

    if method == "tools/call":
        params = req.get("params")
        if not isinstance(params, dict) or not params.get("name"):
            return _jsonrpc_error(req_id, -32602, "Invalid params: 'name' is required."), None
        tool_name = str(params["name"])
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_args, dict):
            return _jsonrpc_error(req_id, -32602, "Invalid params: 'arguments' must be an object."), None

        out = handle_tool(tool_name, tool_args)
        is_err = "error" in out

        # Charge PPE event only on successful execution of a recognized tool
        if not is_err and tool_name in TOOL_PPE_EVENTS:
            charge_apify_event(TOOL_PPE_EVENTS[tool_name], count=1, request_id=actor_request_id)

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(out, ensure_ascii=False, indent=2),
                    }
                ],
                "isError": is_err,
            },
        }, None

    if req_id is None:
        return None, None
    return _jsonrpc_error(req_id, -32601, f"Unsupported method: {method}"), None


class MCPRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Compact structured stderr logs (never print headers/tokens)
        sys.stderr.write(f"[HTTP] {self.address_string()} {format % args}\n")

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, Accept, Mcp-Session-Id, MCP-Protocol-Version, "
            "X-Actor-Request-ID, x-apify-container-server-readiness-probe",
        )
        self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

    def _send_json(
        self,
        status: int,
        payload: Any,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_empty(self, status: int, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()

    def do_OPTIONS(self) -> None:
        self._send_empty(204)

    def do_DELETE(self) -> None:
        path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
        if path in ("/", "/mcp"):
            self._send_empty(204)
            return
        self._send_json(404, {"error": "Not found"})

    def do_GET(self) -> None:
        path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
        is_probe = self.headers.get("x-apify-container-server-readiness-probe") is not None

        if path in ("/", "/health"):
            self._send_json(
                200,
                {
                    "status": "ok",
                    "name": SERVER_INFO["name"],
                    "version": SERVER_INFO["version"],
                    "transport": "streamable-http",
                    "mcp_endpoint": "/mcp",
                    "tool_count": len(TOOLS),
                    "tools": [t["name"] for t in TOOLS],
                    "readiness_probe": is_probe,
                    "ppe_enabled": is_ppe_configured(),
                    "db_stats": get_db_stats(),
                },
            )
            return

        if path == "/mcp":
            # Per MCP Streamable HTTP spec, return 405 when SSE stream is not offered on GET /mcp
            self._send_json(
                405,
                {
                    "error": "Method Not Allowed: send JSON-RPC 2.0 requests via POST /mcp.",
                    "mcp_endpoint": "/mcp",
                },
                extra_headers={"Allow": "POST, DELETE, OPTIONS"},
            )
            return

        self._send_json(404, {"error": f"Unknown path: {path}"})

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
        if path not in ("/", "/mcp"):
            self._send_json(404, {"error": f"Unknown path: {path}. Use POST /mcp."})
            return

        try:
            content_length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, _jsonrpc_error(None, -32700, "Invalid Content-Length header."))
            return

        if content_length <= 0:
            self._send_json(400, _jsonrpc_error(None, -32700, "Empty request body."))
            return
        if content_length > MAX_BODY_BYTES:
            self._send_json(413, _jsonrpc_error(None, -32600, "Request body exceeds 1 MiB limit."))
            return

        raw_body = self.rfile.read(content_length)
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(400, _jsonrpc_error(None, -32700, f"Parse error: {exc}"))
            return

        actor_request_id = self.headers.get("X-Actor-Request-ID")

        if isinstance(payload, list):
            if not payload:
                self._send_json(400, _jsonrpc_error(None, -32600, "Empty JSON-RPC batch."))
                return
            responses: list[dict[str, Any]] = []
            session_id: str | None = None
            for item in payload:
                resp, sid = dispatch_jsonrpc(item, actor_request_id=actor_request_id)
                if sid:
                    session_id = sid
                if resp is not None:
                    responses.append(resp)
            if not responses:
                self._send_empty(202)
                return
            headers = {"Mcp-Session-Id": session_id} if session_id else None
            self._send_json(200, responses, extra_headers=headers)
            return

        resp, session_id = dispatch_jsonrpc(payload, actor_request_id=actor_request_id)
        if resp is None:
            self._send_empty(202)
            return
        headers = {"Mcp-Session-Id": session_id} if session_id else None
        self._send_json(200, resp, extra_headers=headers)


def _load_startup_options() -> tuple[list[str], int]:
    """Read optional prewarm list & defaultLimit from env or Apify default KV store INPUT.json."""
    prewarm: list[str] = []
    default_limit = 10

    env_prewarm = (os.environ.get("ATS_DELTA_PREWARM_COMPANIES") or "").strip()
    if env_prewarm:
        prewarm.extend([x.strip() for x in env_prewarm.split(",") if x.strip()])

    kv_input = Path(
        os.environ.get("APIFY_LOCAL_STORAGE_DIR") or (BASE_DIR / "storage")
    ) / "key_value_stores" / "default" / "INPUT.json"
    if kv_input.exists():
        try:
            data = json.loads(kv_input.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if isinstance(data.get("prewarmCompanies"), list):
                    for entry in data["prewarmCompanies"]:
                        if isinstance(entry, str) and entry.strip():
                            prewarm.append(entry.strip())
                if isinstance(data.get("defaultLimit"), int):
                    default_limit = max(1, min(data["defaultLimit"], 25))
        except Exception:
            pass

    return list(dict.fromkeys(prewarm)), default_limit


def _background_prewarm(entries: list[str]) -> None:
    for entry in entries:
        if ":" in entry:
            ats, slug = entry.split(":", 1)
            ats = ats.strip().lower()
            slug = slug.strip()
        else:
            ats, slug = "auto", entry.strip()
        if not slug:
            continue
        res = _run_sync_company_ats_live({"ats": ats, "company": slug})
        ok = res.get("ok", False)
        sys.stderr.write(f"[PREWARM] {ats}:{slug} ok={ok} jobs={res.get('jobs_fetched', 0)}\n")


def main() -> int:
    global _DEFAULT_LIMIT

    db_path = ensure_db_initialized()
    prewarm_list, _DEFAULT_LIMIT = _load_startup_options()

    host = os.environ.get("HOST") or "0.0.0.0"
    port = int(
        os.environ.get("ACTOR_STANDBY_PORT")
        or os.environ.get("ACTOR_WEB_SERVER_PORT")
        or os.environ.get("PORT")
        or "4321"
    )

    httpd = ThreadingHTTPServer((host, port), MCPRequestHandler)
    httpd.daemon_threads = True

    def _shutdown_handler(signum: int, _frame: Any) -> None:
        sys.stderr.write(f"[SERVER] Received signal {signum}, shutting down gracefully...\n")
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown_handler)
    signal.signal(signal.SIGINT, _shutdown_handler)

    if prewarm_list:
        threading.Thread(target=_background_prewarm, args=(prewarm_list,), daemon=True).start()

    sys.stderr.write(
        f"[SERVER] {SERVER_INFO['name']} v{SERVER_INFO['version']} listening on http://{host}:{port} "
        f"(mcp=/mcp, db={db_path}, tools={len(TOOLS)}, ppe={is_ppe_configured()})\n"
    )
    sys.stderr.flush()

    try:
        httpd.serve_forever(poll_interval=0.25)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
