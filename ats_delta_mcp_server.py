#!/usr/bin/env python3
"""
ats_delta_mcp_server.py — Zero-Dependency MCP JSON-RPC 2.0 Stdio Server for ATS-Delta

Exposes 4 read-only, budget-capped tools (max 25 rows/call to protect LLM context & token bills)
directly over the local SQLite WAL + FTS5 ATS-Delta database:
  1. search_ats_jobs
  2. get_tech_stack_ranking
  3. get_company_hiring_pulse
  4. get_recent_delta_events
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

DB_PATH = Path(os.environ.get("ATS_DELTA_DB") or (Path(__file__).resolve().parent / "ats_delta.sqlite3"))
SERVER_INFO = {"name": "ats-delta-mcp", "version": "0.1.0"}

TOOLS = [
    {
        "name": "search_ats_jobs",
        "description": "Search live public direct-hire ATS jobs across Greenhouse, Lever, Ashby, and SmartRecruiters with optional remote, salary, and tech_stack filters (strictly capped at 25 results).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "FTS5 keyword query (e.g. 'mcp OR agent', 'rust', 'staff engineer')"},
                "company": {"type": "string", "description": "Optional company slug filter"},
                "tech_stack": {"type": "string", "description": "Optional single tech signal filter (e.g. 'mcp', 'rust', 'snowflake')"},
                "remote_only": {"type": "boolean", "default": False},
                "min_salary": {"type": "number", "description": "Minimum transparent base salary filter"},
                "limit": {"type": "integer", "default": 10, "maximum": 25},
            },
        },
    },
    {
        "name": "get_tech_stack_ranking",
        "description": "Aggregate real hiring demand by technology/AI stack across tracked companies (returns distinct company coverage + active job count).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "top_n": {"type": "integer", "default": 15, "maximum": 35},
            },
        },
    },
    {
        "name": "get_company_hiring_pulse",
        "description": "Get live hiring pulse for a specific company slug: active job count, remote share, salary transparency count, top tech signals, and recent roles.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "company": {"type": "string", "description": "Company slug (e.g. 'anthropic', 'stripe', 'openai', 'linear')"},
            },
            "required": ["company"],
        },
    },
    {
        "name": "get_recent_delta_events",
        "description": "Fetch recent job Delta events (opened / reopened / closed / salary_change) to detect buying signals or hiring surges.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_type": {"type": "string", "enum": ["opened", "reopened", "closed", "salary_change"]},
                "company": {"type": "string"},
                "limit": {"type": "integer", "default": 15, "maximum": 25},
            },
        },
    },
]


def open_ro() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def handle_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if not DB_PATH.exists():
        return {"error": f"Database not found at {DB_PATH}. Run ats_delta_engine.py first."}

    conn = open_ro()
    try:
        if name == "search_ats_jobs":
            limit = max(1, min(int(args.get("limit") or 10), 25))
            where = ["j.is_active = 1"]
            params: list[Any] = []
            join_fts = ""
            if args.get("query"):
                join_fts = "JOIN jobs_fts f ON f.rowid = j.rowid"
                where.append("jobs_fts MATCH ?")
                params.append(str(args["query"]))
            if args.get("company"):
                where.append("lower(j.company) = lower(?)")
                params.append(str(args["company"]))
            if args.get("tech_stack"):
                where.append("',' || lower(j.tech_signals) || ',' LIKE ?")
                params.append(f"%,{str(args['tech_stack']).lower()},%")
            if args.get("remote_only"):
                where.append("j.is_remote = 1")
            if args.get("min_salary"):
                where.append("j.salary_min >= ?")
                params.append(float(args["min_salary"]))
            sql = f"""
                SELECT j.ats, j.company, j.title, j.department, j.location, j.is_remote,
                       j.visa_flag, j.salary_min, j.salary_max, j.salary_currency,
                       j.tech_signals, j.published_at, j.job_url
                FROM jobs j {join_fts}
                WHERE {' AND '.join(where)}
                ORDER BY j.published_at DESC
                LIMIT ?
            """
            params.append(limit)
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            return {"count": len(rows), "jobs": rows}

        if name == "get_tech_stack_ranking":
            top_n = max(1, min(int(args.get("top_n") or 15), 35))
            jobs_cnt: dict[str, int] = {}
            cos_set: dict[str, set[str]] = {}
            for r in conn.execute("SELECT company, tech_signals FROM jobs WHERE is_active=1 AND tech_signals != ''"):
                for s in r["tech_signals"].split(","):
                    if not s:
                        continue
                    jobs_cnt[s] = jobs_cnt.get(s, 0) + 1
                    cos_set.setdefault(s, set()).add(r["company"])
            ranked = sorted(jobs_cnt.items(), key=lambda x: (len(cos_set[x[0]]), x[1]), reverse=True)[:top_n]
            return {
                "ranking": [
                    {"tech": k, "companies": len(cos_set[k]), "active_jobs": v}
                    for k, v in ranked
                ]
            }

        if name == "get_company_hiring_pulse":
            comp = str(args.get("company") or "").strip().lower()
            rows = conn.execute(
                "SELECT * FROM jobs WHERE is_active=1 AND lower(company)=?",
                (comp,),
            ).fetchall()
            if not rows:
                return {"company": comp, "active_jobs": 0, "note": "No active jobs tracked for this slug."}
            tech_freq: dict[str, int] = {}
            for r in rows:
                for s in (r["tech_signals"] or "").split(","):
                    if s:
                        tech_freq[s] = tech_freq.get(s, 0) + 1
            top_tech = sorted(tech_freq.items(), key=lambda x: x[1], reverse=True)[:10]
            return {
                "company": comp,
                "ats": rows[0]["ats"],
                "active_jobs": len(rows),
                "remote_jobs": sum(1 for r in rows if r["is_remote"] == 1),
                "salary_transparent_jobs": sum(1 for r in rows if r["salary_min"] is not None),
                "visa_signal_jobs": sum(1 for r in rows if r["visa_flag"] == 1),
                "top_tech_signals": [{"tech": k, "jobs": v} for k, v in top_tech],
                "sample_roles": [
                    {"title": r["title"], "location": r["location"], "url": r["job_url"]}
                    for r in rows[:8]
                ],
            }

        if name == "get_recent_delta_events":
            limit = max(1, min(int(args.get("limit") or 15), 25))
            where = ["1=1"]
            params = []
            if args.get("event_type"):
                where.append("event_type = ?")
                params.append(str(args["event_type"]))
            if args.get("company"):
                where.append("lower(company) = lower(?)")
                params.append(str(args["company"]))
            rows = [
                dict(r)
                for r in conn.execute(
                    f"SELECT event_ts, event_type, ats, company, title, detail FROM job_events WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
                    [*params, limit],
                ).fetchall()
            ]
            return {"count": len(rows), "events": rows}

        return {"error": f"Unknown tool: {name}"}
    finally:
        conn.close()


def send(msg: dict[str, Any]) -> None:
    try:
        sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        sys.exit(0)


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = req.get("id")
        method = req.get("method")
        if method == "initialize":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = req.get("params") or {}
            tname = params.get("name") or ""
            targs = params.get("arguments") or {}
            out = handle_tool(tname, targs)
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}],
                    "isError": "error" in out,
                },
            })
        elif req_id is not None:
            send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unsupported method: {method}"}})


if __name__ == "__main__":
    main()
