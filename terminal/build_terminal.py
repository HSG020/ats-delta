#!/usr/bin/env python3
"""
build_terminal.py — Zero-fake-data pipeline for the ATS-Delta Intelligence Terminal.

Reads ats_delta.sqlite3 from the repository root (read-only)
and generates dist/data.json with:
  - Global overview KPIs & ATS platform breakdown
  - Top 25 tech stack cross-company penetration ranking + head-to-head overlap matrices
  - USD salary histogram & percentiles (p25/p50/p75/p90) + remote scope + source age buckets
  - B2B buying intent triggers & tech_stack_delta shift summary
  - Complete 270 active companies hiring pulse index (with tech tags, intents, salary stats)
  - Curated 120 high-salary USD direct-hire & B2B buying intent role samples
  - Hard zero-email PII assertion across the entire serialized payload
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent
DB_PATH = ROOT_DIR.parent / "ats_delta.sqlite3"
OUT_PATH = ROOT_DIR / "dist" / "data.json"

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)")

TECH_LABELS = {
    "python": "Python",
    "agent": "Agent",
    "llm": "LLM",
    "typescript": "TypeScript",
    "react": "React",
    "kubernetes": "Kubernetes",
    "terraform": "Terraform",
    "salesforce": "Salesforce",
    "claude": "Claude",
    "snowflake": "Snowflake",
    "mcp": "MCP",
    "kafka": "Kafka",
    "airflow": "Airflow",
    "rag": "RAG",
    "workday": "Workday",
    "dbt": "dbt",
    "rust": "Rust",
    "gdpr": "GDPR",
    "databricks": "Databricks",
    "pytorch": "PyTorch",
    "netsuite": "NetSuite",
    "redis": "Redis",
    "openai": "OpenAI",
    "postgres": "Postgres",
    "bigquery": "BigQuery",
    "swift": "Swift",
    "hipaa": "HIPAA",
    "opentelemetry": "OpenTelemetry",
    "hubspot": "HubSpot",
    "fedramp": "FedRAMP",
    "golang": "Go",
    "ray": "Ray",
    "gemini": "Gemini",
    "flink": "Flink",
    "graphql": "GraphQL",
    "cuda": "CUDA",
    "clickhouse": "ClickHouse",
    "duckdb": "DuckDB",
    "langgraph": "LangGraph",
    "vllm": "vLLM",
    "adyen": "Adyen",
    "iso27001": "ISO 27001",
}

TECH_CATEGORY = {
    "agent": "ai",
    "llm": "ai",
    "claude": "ai",
    "mcp": "ai",
    "rag": "ai",
    "pytorch": "ai",
    "openai": "ai",
    "ray": "ai",
    "gemini": "ai",
    "cuda": "ai",
    "langgraph": "ai",
    "vllm": "ai",
    "python": "lang",
    "typescript": "lang",
    "react": "lang",
    "rust": "lang",
    "swift": "lang",
    "golang": "lang",
    "graphql": "lang",
    "kubernetes": "infra",
    "terraform": "infra",
    "opentelemetry": "infra",
    "snowflake": "data",
    "kafka": "data",
    "airflow": "data",
    "dbt": "data",
    "databricks": "data",
    "redis": "data",
    "postgres": "data",
    "bigquery": "data",
    "flink": "data",
    "clickhouse": "data",
    "duckdb": "data",
    "salesforce": "biz",
    "workday": "biz",
    "netsuite": "biz",
    "hubspot": "biz",
    "adyen": "biz",
    "gdpr": "sec",
    "hipaa": "sec",
    "fedramp": "sec",
    "iso27001": "sec",
}

INTENT_META = {
    "ai_infra_buildout": {"label": "AI 基建扩建", "en": "AI Infra Buildout", "buyer": "GPU / 推理云 / 可观测 / Eval 工具"},
    "compliance_push": {"label": "合规审计推进", "en": "Compliance Push", "buyer": "SOC 2 / GDPR / FedRAMP 自动化"},
    "first_security_hire": {"label": "首位安全官招募", "en": "First Security Hire", "buyer": "云安全 / 零信任 / 渗透测试"},
    "data_migration": {"label": "数据架构迁移", "en": "Data Migration", "buyer": "ETL / 数仓 / 实时流咨询"},
}

ATS_ORDER = ["greenhouse", "smartrecruiters", "lever", "ashby"]
ATS_LABELS = {
    "greenhouse": "Greenhouse",
    "smartrecruiters": "SmartRecruiters",
    "lever": "Lever",
    "ashby": "Ashby",
}


def sanitize_text(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    s = re.sub(r"\s+", " ", s)
    s = EMAIL_RE.sub("[redacted-email]", s)
    s = PHONE_RE.sub("[redacted-phone]", s)
    return s


def parse_tags(raw: Any) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in str(raw).split(","):
        t = part.strip().lower()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = (len(sorted_vals) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 0)


def build_payload() -> dict[str, Any]:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"Missing database: {DB_PATH}")

    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    try:
        pool_total = int(cur.execute("SELECT COUNT(*) FROM companies").fetchone()[0])
        pool_status_200 = int(cur.execute("SELECT COUNT(*) FROM companies WHERE last_status = 200").fetchone()[0])
        total_events = int(cur.execute("SELECT COUNT(*) FROM job_events").fetchone()[0])
        poll_range = cur.execute(
            "SELECT MIN(last_polled_at), MAX(last_polled_at) FROM companies WHERE active_jobs > 0"
        ).fetchone()
        pub_range = cur.execute(
            "SELECT MIN(published_at), MAX(published_at) FROM jobs WHERE is_active = 1 AND published_at IS NOT NULL AND published_at != ''"
        ).fetchone()

        # Load active companies metadata
        company_rows = cur.execute(
            """
            SELECT ats, slug, display_name, region, domain, active_jobs, poll_tier,
                   last_polled_at, discovery_source, is_gov_sponsor
            FROM companies
            WHERE active_jobs > 0
            ORDER BY active_jobs DESC, slug ASC
            """
        ).fetchall()

        company_meta: dict[tuple[str, str], dict[str, Any]] = {}
        for r in company_rows:
            key = (r["ats"], r["slug"])
            name = sanitize_text(r["display_name"]) or sanitize_text(r["slug"])
            company_meta[key] = {
                "ats": r["ats"],
                "slug": sanitize_text(r["slug"]),
                "name": name,
                "region": r["region"] or "us",
                "domain": sanitize_text(r["domain"]),
                "poll_tier": r["poll_tier"] or "warm",
                "active_jobs": 0,
                "remote_jobs": 0,
                "salary_jobs": 0,
                "high_salary_jobs": 0,
                "salary_min_floor_200k": 0,
                "intent_jobs": 0,
                "delta_jobs": 0,
                "visa_jobs": 0,
                "old_60d_jobs": 0,
                "max_salary_usd": 0,
                "salary_mids": [],
                "tech_counts": Counter(),
                "intent_counts": Counter(),
                "delta_counts": Counter(),
                "latest_pub": "",
                "sample_roles": [],
            }

        # Stream all active jobs for exact zero-loss aggregation
        tech_companies: dict[str, set[tuple[str, str]]] = defaultdict(set)
        tech_jobs: Counter[str] = Counter()
        tech_salary_mids: dict[str, list[float]] = defaultdict(list)
        tech_remote_jobs: Counter[str] = Counter()

        intent_companies: dict[str, set[tuple[str, str]]] = defaultdict(set)
        intent_jobs: Counter[str] = Counter()

        delta_companies: dict[str, set[tuple[str, str]]] = defaultdict(set)
        delta_jobs: Counter[str] = Counter()

        ats_jobs: Counter[str] = Counter()
        ats_companies: dict[str, set[tuple[str, str]]] = defaultdict(set)
        ats_remote: Counter[str] = Counter()
        ats_salary: Counter[str] = Counter()
        ats_intent: Counter[str] = Counter()

        remote_scope_counts: Counter[str] = Counter()
        currency_counts: Counter[str] = Counter()
        visa_tier_counts: Counter[str] = Counter()
        age_buckets = {"0-7d": 0, "8-30d": 0, "31-60d": 0, "60d+": 0, "unknown": 0}
        salary_buckets = [
            {"id": "<100K", "label": "<$100K", "min": 0, "max": 99999, "count": 0},
            {"id": "100-149K", "label": "$100-149K", "min": 100000, "max": 149999, "count": 0},
            {"id": "150-199K", "label": "$150-199K", "min": 150000, "max": 199999, "count": 0},
            {"id": "200-249K", "label": "$200-249K", "min": 200000, "max": 249999, "count": 0},
            {"id": "250-299K", "label": "$250-299K", "min": 250000, "max": 299999, "count": 0},
            {"id": "300-399K", "label": "$300-399K", "min": 300000, "max": 399999, "count": 0},
            {"id": "400-499K", "label": "$400-499K", "min": 400000, "max": 499999, "count": 0},
            {"id": "500K+", "label": "$500K+", "min": 500000, "max": 999999999, "count": 0},
        ]

        all_salary_mids: list[float] = []
        total_jobs = 0
        total_remote = 0
        total_raw_salary = 0
        total_usd_salary = 0
        total_high_salary_max = 0
        total_high_salary_min = 0
        total_intent_jobs = 0
        total_delta_jobs = 0
        total_visa_flag = 0
        total_old_60d = 0
        total_ghost = 0

        # Track candidate pools for Top 120 curated role feed
        high_sal_candidates: list[dict[str, Any]] = []
        intent_candidates: list[dict[str, Any]] = []
        delta_candidates: list[dict[str, Any]] = []

        jobs_sql = """
            SELECT ats, company, job_id, title, department, location, is_remote, remote_scope,
                   visa_flag, visa_sponsor_verified, salary_min, salary_max, salary_currency,
                   salary_min_usd, salary_max_usd, tech_signals, tech_stack_delta, intent_tags,
                   published_at, source_age_days, is_ghost_risk, job_url
            FROM jobs
            WHERE is_active = 1
        """

        for r in cur.execute(jobs_sql):
            total_jobs += 1
            ats = r["ats"]
            slug = r["company"]
            ckey = (ats, slug)
            c = company_meta.get(ckey)
            if c is None:
                c = {
                    "ats": ats,
                    "slug": sanitize_text(slug),
                    "name": sanitize_text(slug),
                    "region": "us",
                    "domain": "",
                    "poll_tier": "warm",
                    "active_jobs": 0,
                    "remote_jobs": 0,
                    "salary_jobs": 0,
                    "high_salary_jobs": 0,
                    "salary_min_floor_200k": 0,
                    "intent_jobs": 0,
                    "delta_jobs": 0,
                    "visa_jobs": 0,
                    "old_60d_jobs": 0,
                    "max_salary_usd": 0,
                    "salary_mids": [],
                    "tech_counts": Counter(),
                    "intent_counts": Counter(),
                    "delta_counts": Counter(),
                    "latest_pub": "",
                    "sample_roles": [],
                }
                company_meta[ckey] = c

            c["active_jobs"] += 1
            ats_jobs[ats] += 1
            ats_companies[ats].add(ckey)

            is_remote = int(r["is_remote"] or 0) == 1
            if is_remote:
                total_remote += 1
                c["remote_jobs"] += 1
                ats_remote[ats] += 1

            rscope = r["remote_scope"] or "onsite"
            remote_scope_counts[rscope] += 1

            if r["salary_min"] or r["salary_max"]:
                total_raw_salary += 1
            curr = (r["salary_currency"] or "").strip().upper()
            if curr:
                currency_counts[curr] += 1

            smin = float(r["salary_min_usd"]) if r["salary_min_usd"] is not None else 0.0
            smax = float(r["salary_max_usd"]) if r["salary_max_usd"] is not None else 0.0
            has_usd = smin > 0 or smax > 0
            smid = 0.0
            if has_usd:
                if smin > 0 and smax > 0:
                    smid = (smin + smax) / 2.0
                else:
                    smid = max(smin, smax)
                eff_max = max(smin, smax)
                total_usd_salary += 1
                c["salary_jobs"] += 1
                ats_salary[ats] += 1
                all_salary_mids.append(smid)
                c["salary_mids"].append(smid)
                if eff_max > c["max_salary_usd"]:
                    c["max_salary_usd"] = int(round(eff_max))
                if eff_max >= 200000:
                    total_high_salary_max += 1
                    c["high_salary_jobs"] += 1
                if smin >= 200000:
                    total_high_salary_min += 1
                    c["salary_min_floor_200k"] += 1
                for b in salary_buckets:
                    if b["min"] <= eff_max <= b["max"]:
                        b["count"] += 1
                        break

            techs = parse_tags(r["tech_signals"])
            for t in techs:
                tech_jobs[t] += 1
                tech_companies[t].add(ckey)
                c["tech_counts"][t] += 1
                if is_remote:
                    tech_remote_jobs[t] += 1
                if smid > 0:
                    tech_salary_mids[t].append(smid)

            intents = parse_tags(r["intent_tags"])
            if intents:
                total_intent_jobs += 1
                c["intent_jobs"] += 1
                ats_intent[ats] += 1
                for it in intents:
                    intent_jobs[it] += 1
                    intent_companies[it].add(ckey)
                    c["intent_counts"][it] += 1

            deltas = parse_tags(r["tech_stack_delta"])
            if deltas:
                total_delta_jobs += 1
                c["delta_jobs"] += 1
                for dt in deltas:
                    delta_jobs[dt] += 1
                    delta_companies[dt].add(ckey)
                    c["delta_counts"][dt] += 1

            if int(r["visa_flag"] or 0) == 1:
                total_visa_flag += 1
                c["visa_jobs"] += 1
            visa_tier_counts[r["visa_sponsor_verified"] or "unverified"] += 1

            if int(r["is_ghost_risk"] or 0) == 1:
                total_ghost += 1

            age = r["source_age_days"]
            if age is None:
                age_buckets["unknown"] += 1
            elif age <= 7:
                age_buckets["0-7d"] += 1
            elif age <= 30:
                age_buckets["8-30d"] += 1
            elif age <= 60:
                age_buckets["31-60d"] += 1
            else:
                age_buckets["60d+"] += 1
                total_old_60d += 1
                c["old_60d_jobs"] += 1

            pub_at = (r["published_at"] or "")[:10]
            if pub_at and pub_at > c["latest_pub"]:
                c["latest_pub"] = pub_at

            # Save concise role record for candidate selection & company drawer
            eff_max_val = int(round(max(smin, smax))) if has_usd else 0
            eff_min_val = int(round(smin)) if smin > 0 else 0
            if has_usd or intents or deltas:
                role_obj = {
                    "id": f"{ats}:{slug}:{sanitize_text(r['job_id'])}",
                    "ats": ats,
                    "slug": c["slug"],
                    "company": c["name"],
                    "title": sanitize_text(r["title"]),
                    "dept": sanitize_text(r["department"]),
                    "location": sanitize_text(r["location"]),
                    "remote": is_remote,
                    "scope": rscope,
                    "min_usd": eff_min_val,
                    "max_usd": eff_max_val,
                    "curr": curr or "USD",
                    "tech": techs[:6],
                    "delta": deltas[:4],
                    "intent": intents,
                    "age_d": int(age) if age is not None else None,
                    "pub": pub_at,
                    "url": sanitize_text(r["job_url"]),
                    "visa": r["visa_sponsor_verified"] or "unverified",
                }
                if eff_max_val >= 200000 and eff_min_val >= 150000:
                    high_sal_candidates.append(role_obj)
                if intents:
                    intent_candidates.append(role_obj)
                if deltas and (eff_max_val >= 140000 or is_remote):
                    delta_candidates.append(role_obj)

        all_salary_mids.sort()
        total_companies = len(company_meta)

        # Build Top 25 Tech Stack Ranking (by distinct company coverage, tie-break by job count)
        sorted_tech = sorted(
            tech_companies.items(),
            key=lambda kv: (-len(kv[1]), -tech_jobs[kv[0]], kv[0]),
        )
        top25_tech = []
        for rank, (slug_t, cset) in enumerate(sorted_tech[:25], start=1):
            mids = sorted(tech_salary_mids.get(slug_t, []))
            top25_tech.append({
                "rank": rank,
                "key": slug_t,
                "label": TECH_LABELS.get(slug_t, slug_t.title()),
                "category": TECH_CATEGORY.get(slug_t, "other"),
                "companies": len(cset),
                "share_pct": round(len(cset) * 100.0 / total_companies, 1),
                "jobs": int(tech_jobs[slug_t]),
                "remote_pct": round(tech_remote_jobs[slug_t] * 100.0 / max(1, tech_jobs[slug_t]), 1),
                "median_usd": int(percentile(mids, 0.5)) if mids else 0,
            })

        # Ensure comparison signals (even outside top 25, e.g., gemini/cuda/clickhouse/duckdb) are available
        spotlight_keys = ["agent", "llm", "claude", "openai", "mcp", "rust", "gemini", "cuda", "clickhouse", "duckdb"]
        spotlight_stats = {}
        for k in spotlight_keys:
            cset = tech_companies.get(k, set())
            mids = sorted(tech_salary_mids.get(k, []))
            spotlight_stats[k] = {
                "key": k,
                "label": TECH_LABELS.get(k, k.title()),
                "companies": len(cset),
                "share_pct": round(len(cset) * 100.0 / total_companies, 1),
                "jobs": int(tech_jobs.get(k, 0)),
                "remote_pct": round(tech_remote_jobs.get(k, 0) * 100.0 / max(1, tech_jobs.get(k, 0)), 1),
                "median_usd": int(percentile(mids, 0.5)) if mids else 0,
            }

        def overlap_pair(a: str, b: str) -> dict[str, Any]:
            ca = tech_companies.get(a, set())
            cb = tech_companies.get(b, set())
            both = ca & cb
            return {
                "a": a,
                "a_label": TECH_LABELS.get(a, a.title()),
                "a_total": len(ca),
                "a_only": len(ca - cb),
                "a_jobs": int(tech_jobs.get(a, 0)),
                "b": b,
                "b_label": TECH_LABELS.get(b, b.title()),
                "b_total": len(cb),
                "b_only": len(cb - ca),
                "b_jobs": int(tech_jobs.get(b, 0)),
                "both": len(both),
                "union": len(ca | cb),
                "ratio": round(len(ca) / max(1, len(cb)), 2),
                "diff": len(ca) - len(cb),
            }

        comparisons = {
            "claude_vs_openai": overlap_pair("claude", "openai"),
            "mcp_vs_rust": overlap_pair("mcp", "rust"),
            "agent_vs_llm": overlap_pair("agent", "llm"),
        }

        # Intent summary
        intent_list = []
        for k, meta in INTENT_META.items():
            intent_list.append({
                "key": k,
                "label": meta["label"],
                "en": meta["en"],
                "buyer": meta["buyer"],
                "companies": len(intent_companies.get(k, set())),
                "jobs": int(intent_jobs.get(k, 0)),
            })
        intent_list.sort(key=lambda x: (-x["jobs"], -x["companies"]))

        # Tech stack delta summary
        delta_list = [
            {
                "key": k,
                "label": TECH_LABELS.get(k, k.title()),
                "companies": len(delta_companies[k]),
                "jobs": int(cnt),
            }
            for k, cnt in delta_jobs.most_common(12)
        ]

        # ATS platform distribution
        ats_list = []
        for a in ATS_ORDER:
            if ats_jobs[a] > 0:
                ats_list.append({
                    "key": a,
                    "label": ATS_LABELS[a],
                    "companies": len(ats_companies[a]),
                    "jobs": int(ats_jobs[a]),
                    "share_pct": round(ats_jobs[a] * 100.0 / total_jobs, 1),
                    "remote_jobs": int(ats_remote[a]),
                    "salary_jobs": int(ats_salary[a]),
                    "intent_jobs": int(ats_intent[a]),
                })

        # Select curated Top 120 roles (balanced diversity across companies, high pay, and B2B buying intent)
        selected_roles: list[dict[str, Any]] = []
        seen_role_ids: set[str] = set()
        company_role_cap: Counter[str] = Counter()

        # Pass 1: Top high-salary roles (max 3 per company so feed spans the market, not just 2 labs)
        high_sal_candidates.sort(key=lambda x: (-x["min_usd"], -x["max_usd"], (x["age_d"] if x["age_d"] is not None else 999)))
        for role in high_sal_candidates:
            if len(selected_roles) >= 56:
                break
            ck = f"{role['ats']}:{role['slug']}"
            if company_role_cap[ck] >= 3:
                continue
            if role["id"] in seen_role_ids:
                continue
            # Filter out obvious currency/OTE outlier where max >= 5x min and min < 120k (already excluded by min>=150k)
            seen_role_ids.add(role["id"])
            company_role_cap[ck] += 1
            selected_roles.append(role)

        # Pass 2: B2B buying intent triggers (prioritize first_security_hire, data_migration, compliance_push, ai_infra_buildout)
        def intent_priority(role: dict[str, Any]) -> tuple[int, int, int, int]:
            tags = set(role["intent"])
            prio = 3
            if "data_migration" in tags:
                prio = 0
            elif "first_security_hire" in tags:
                prio = 1
            elif "compliance_push" in tags:
                prio = 2
            return (prio, -role["max_usd"], (role["age_d"] if role["age_d"] is not None else 999), -int(role["remote"]))

        intent_candidates.sort(key=intent_priority)
        for role in intent_candidates:
            if len(selected_roles) >= 106:
                break
            ck = f"{role['ats']}:{role['slug']}"
            if company_role_cap[ck] >= 3:
                continue
            if role["id"] in seen_role_ids:
                continue
            seen_role_ids.add(role["id"])
            company_role_cap[ck] += 1
            selected_roles.append(role)

        # Pass 3: Fill remaining up to 120 with fresh tech_stack_delta roles (diverse companies)
        delta_candidates.sort(key=lambda x: ((x["age_d"] if x["age_d"] is not None else 999), -x["max_usd"]))
        for role in delta_candidates:
            if len(selected_roles) >= 120:
                break
            ck = f"{role['ats']}:{role['slug']}"
            if company_role_cap[ck] >= 3:
                continue
            if role["id"] in seen_role_ids:
                continue
            seen_role_ids.add(role["id"])
            company_role_cap[ck] += 1
            selected_roles.append(role)

        # Final safety top-up if < 120
        if len(selected_roles) < 120:
            for role in high_sal_candidates + intent_candidates:
                if len(selected_roles) >= 120:
                    break
                if role["id"] in seen_role_ids:
                    continue
                seen_role_ids.add(role["id"])
                selected_roles.append(role)

        # Index curated roles by company for company pulse drawer
        roles_by_company: dict[str, list[str]] = defaultdict(list)
        for role in selected_roles:
            roles_by_company[f"{role['ats']}:{role['slug']}"].append(role["id"])

        # Top 25 tech keys for compact matrix flags on companies
        top25_keys = [t["key"] for t in top25_tech]
        all_filter_keys = set(top25_keys) | set(spotlight_keys)

        # Build compact 270 active companies array
        companies_out = []
        for c in sorted(company_meta.values(), key=lambda x: (-x["active_jobs"], x["slug"])):
            mids = sorted(c["salary_mids"])
            tech_list = [k for k, _ in c["tech_counts"].most_common(18)]
            tech_map = {k: int(v) for k, v in c["tech_counts"].items() if k in all_filter_keys}
            intents_list = [k for k, _ in c["intent_counts"].most_common()]
            deltas_list = [k for k, _ in c["delta_counts"].most_common(8)]
            companies_out.append({
                "id": f"{c['ats']}:{c['slug']}",
                "ats": c["ats"],
                "slug": c["slug"],
                "name": c["name"],
                "region": c["region"],
                "domain": c["domain"],
                "tier": c["poll_tier"],
                "jobs": c["active_jobs"],
                "remote": c["remote_jobs"],
                "remote_pct": round(c["remote_jobs"] * 100.0 / max(1, c["active_jobs"]), 1),
                "sal_jobs": c["salary_jobs"],
                "sal_200k": c["high_salary_jobs"],
                "sal_floor_200k": c["salary_min_floor_200k"],
                "med_usd": int(percentile(mids, 0.5)) if mids else 0,
                "max_usd": c["max_salary_usd"],
                "intent_jobs": c["intent_jobs"],
                "intents": intents_list,
                "intent_map": {k: int(v) for k, v in c["intent_counts"].items()},
                "delta_jobs": c["delta_jobs"],
                "deltas": deltas_list,
                "visa_jobs": c["visa_jobs"],
                "old_60d": c["old_60d_jobs"],
                "latest_pub": c["latest_pub"],
                "tech": tech_list,
                "tech_map": tech_map,
                "tech_count": len(c["tech_counts"]),
                "sample_role_ids": roles_by_company.get(f"{c['ats']}:{c['slug']}", []),
            })

        payload: dict[str, Any] = {
            "meta": {
                "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "source_db": "ats_delta.sqlite3",
                "polled_at_max": poll_range[1] or "",
                "published_at_min": (pub_range[0] or "")[:10],
                "published_at_max": (pub_range[1] or "")[:10],
                "proxy_cost_usd": 0,
                "pii_email_count": 0,
                "curated_roles_count": len(selected_roles),
                "curated_roles_companies": len({f"{r['ats']}:{r['slug']}" for r in selected_roles}),
            },
            "summary": {
                "pool_companies": pool_total,
                "pool_status_200": pool_status_200,
                "active_companies": total_companies,
                "active_jobs": total_jobs,
                "total_events": total_events,
                "remote_jobs": total_remote,
                "remote_pct": round(total_remote * 100.0 / max(1, total_jobs), 1),
                "raw_salary_jobs": total_raw_salary,
                "usd_salary_jobs": total_usd_salary,
                "usd_salary_pct": round(total_usd_salary * 100.0 / max(1, total_jobs), 1),
                "high_salary_max_200k": total_high_salary_max,
                "high_salary_min_200k": total_high_salary_min,
                "salary_p25_usd": int(percentile(all_salary_mids, 0.25)),
                "salary_median_usd": int(percentile(all_salary_mids, 0.50)),
                "salary_p75_usd": int(percentile(all_salary_mids, 0.75)),
                "salary_p90_usd": int(percentile(all_salary_mids, 0.90)),
                "intent_jobs": total_intent_jobs,
                "intent_companies": len({f"{c['ats']}:{c['slug']}" for c in companies_out if c["intent_jobs"] > 0}),
                "delta_jobs": total_delta_jobs,
                "delta_companies": len({f"{c['ats']}:{c['slug']}" for c in companies_out if c["delta_jobs"] > 0}),
                "visa_flag_jobs": total_visa_flag,
                "source_age_60d_plus": total_old_60d,
                "ghost_risk_jobs": total_ghost,
            },
            "ats_breakdown": ats_list,
            "remote_scope": [
                {"key": k, "count": int(v), "pct": round(v * 100.0 / total_jobs, 1)}
                for k, v in remote_scope_counts.most_common()
            ],
            "salary_histogram": [
                {"id": b["id"], "label": b["label"], "count": b["count"], "pct": round(b["count"] * 100.0 / max(1, total_usd_salary), 1)}
                for b in salary_buckets
            ],
            "currencies_top": [
                {"code": k, "count": int(v)}
                for k, v in currency_counts.most_common(8)
            ],
            "age_buckets": [
                {"key": k, "count": int(age_buckets[k]), "pct": round(age_buckets[k] * 100.0 / total_jobs, 1)}
                for k in ["0-7d", "8-30d", "31-60d", "60d+"]
            ],
            "visa_tiers": {k: int(v) for k, v in visa_tier_counts.items()},
            "comparisons": comparisons,
            "spotlight": spotlight_stats,
            "top25_tech": top25_tech,
            "intent_breakdown": intent_list,
            "delta_breakdown": delta_list,
            "companies": companies_out,
            "roles": selected_roles,
        }

        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        email_hits = EMAIL_RE.findall(serialized)
        if email_hits:
            raise ValueError(f"PII leak detected in output JSON! Found {len(email_hits)} email-like strings: {email_hits[:5]}")

        OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        OUT_PATH.write_text(serialized, encoding="utf-8")

        return {
            "out_path": str(OUT_PATH),
            "bytes": len(serialized.encode("utf-8")),
            "active_companies": total_companies,
            "active_jobs": total_jobs,
            "usd_salary_jobs": total_usd_salary,
            "high_salary_max_200k": total_high_salary_max,
            "intent_jobs": total_intent_jobs,
            "delta_jobs": total_delta_jobs,
            "top25_count": len(top25_tech),
            "curated_roles": len(selected_roles),
            "curated_roles_companies": payload["meta"]["curated_roles_companies"],
            "claude_vs_openai": comparisons["claude_vs_openai"],
            "mcp_vs_rust": comparisons["mcp_vs_rust"],
            "agent_vs_llm": comparisons["agent_vs_llm"],
            "pii_email_hits": len(email_hits),
        }
    finally:
        conn.close()


if __name__ == "__main__":
    report = build_payload()
    print(json.dumps(report, ensure_ascii=False, indent=2))
