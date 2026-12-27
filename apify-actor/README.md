# ATS-Delta MCP Server — Live Tech Hiring, USD Salary & Tech-Stack Intelligence

**Zero-proxy Standby Model Context Protocol (MCP) Server on Apify** that connects AI agents directly to public, unauthenticated employer ATS job boards across **Greenhouse, Ashby, Lever, and SmartRecruiters** — with real-time **SQLite FTS5** search, **FX-normalized annualized USD salaries**, and **6-field Delta hiring intelligence**.

- **Zero Residential Proxies · Zero Login Cookies · Zero Recruiter PII Stored**
- **Instant Cold-Start Live Sync**: Call `sync_company_ats_live` on any public ATS board slug and query it immediately with full-text search, salary bands, and Delta signals.
- **Context-Window Safe**: Hard-capped at 25 rows per tool call to keep LLM agent token costs predictable.
- **Built for AI Agents**: Native **Streamable HTTP MCP (`POST /mcp`)** with Apify Standby readiness probe and transparent **Pay-Per-Event (PPE)** billing.

Explore more agent skills & benchmarks: **[stack.travisbow.com/skills](https://stack.travisbow.com/skills/)** · Creator profile: **[Agensi — Kanye Bow](https://www.agensi.io/r/KANYEBOW?to=/creators/kanye-bow&utm_source=apify)**

---

## Why Use ATS-Delta Instead of LinkedIn Scrapers?

Traditional job scrapers burn residential proxy budgets, break on anti-bot walls, and return stale aggregator reposts. **ATS-Delta** talks directly to the **official public JSON endpoints** of the 4 major tech ATS platforms:

| ATS Platform | Public Endpoint | Structured Compensation | Live Support |
| :--- | :--- | :---: | :---: |
| **Greenhouse** | `boards-api(.eu).greenhouse.io/v1/boards/{slug}/jobs` | Yes (`pay_input_ranges` + fallback) | Yes |
| **Ashby** | `api.ashbyhq.com/posting-api/job-board/{slug}` | Yes (`compensationTiers` + fallback) | Yes |
| **Lever** | `api(.eu).lever.co/v0/postings/{slug}?mode=json` | Yes (`salaryRange` + fallback) | Yes |
| **SmartRecruiters** | `api.smartrecruiters.com/v1/companies/{slug}/postings` | Title/dept/location/remote | Yes |

### 6 Core Delta Intelligence Fields Tracked
1. **`first_seen_at`** — True observation timestamp (never overwritten).
2. **`days_open` vs. `source_age_days`** — Flags stale or suspected ghost postings (`30d+` observed without band updates).
3. **`repost_count`** — Detects roles closed for ≥3 days and reopened/reposted (urgent backfill signal).
4. **`salary_min_usd` / `salary_max_usd` / `salary_band_delta`** — Normalizes hourly/monthly/foreign-currency compensation to annualized USD and flags ≥2% pay raises or cuts.
5. **`tech_stack_delta`** — Detects newly adopted technologies vs. a company's prior hiring baseline (e.g., `mcp`, `claude`, `cuda`, `rust`, `snowflake`, `clickhouse`, `vllm`).
6. **`intent_tags` & `visa_sponsor_verified`** — Extracts B2B GTM procurement triggers (`first_security_hire`, `compliance_push`, `data_migration`, `ai_infra_buildout`) and tiered visa sponsorship classifications.

---

## Exposed MCP Tools (5 Tools)

| Tool Name | Purpose | PPE Event | Price |
| :--- | :--- | :--- | :---: |
| `sync_company_ats_live` | Live-fetch a company's public ATS board (`auto` or explicit ATS), persist into SQLite WAL+FTS5, and compute Delta diffs | `live-company-sync` | `$0.02` |
| `search_ats_jobs` | FTS5 full-text search across active direct-hire roles with `company`, `ats`, `tech_stack`, `remote_only`, and `min_salary` (USD) filters (max 25 rows) | `tool-call` | `$0.005` |
| `get_tech_stack_ranking` | Cross-company hiring demand leaderboard by tech/AI stack (`companies` breadth + `active_jobs` count) | `tool-call` | `$0.005` |
| `get_company_hiring_pulse` | Employer snapshot: active headcount, remote share, salary transparency count, median USD pay, B2B intent tags, top tech signals, and sample roles | `tool-call` | `$0.005` |
| `get_recent_delta_events` | Stream recent `opened`, `reopened`, `reposted`, `closed`, and `salary_change` events | `tool-call` | `$0.005` |

> **Fair Billing**: You are only charged on successful tool execution (`isError: false`). Invalid slugs or 404 board lookups are never charged.

### Example Agent Workflow
1. Call `sync_company_ats_live` with `{"company": "anthropic", "ats": "greenhouse"}` (or `{"company": "linear", "ats": "auto"}`).
2. Call `search_ats_jobs` with `{"query": "mcp OR agent", "min_salary": 180000, "remote_only": false, "limit": 10}`.
3. Call `get_company_hiring_pulse` with `{"company": "anthropic"}` to get median USD pay, remote ratio, and top tech stack signals.
4. Call `get_tech_stack_ranking` with `{"top_n": 15}` to compare employer demand across synced companies.
5. Call `get_recent_delta_events` with `{"event_type": "opened", "limit": 15}` to monitor fresh openings and buying intent.

---

## Connect Your MCP Client (Apify Standby URL)

After deploying to Apify, your Standby endpoint is available at:
`https://<your-apify-username>--ats-delta-mcp.apify.actor/mcp`

Pass your Apify API token via `Authorization: Bearer <APIFY_TOKEN>`.

### Claude Desktop (`claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "ats-delta": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "https://<your-apify-username>--ats-delta-mcp.apify.actor/mcp",
        "--header",
        "Authorization: Bearer ${APIFY_TOKEN}"
      ],
      "env": {
        "APIFY_TOKEN": "<YOUR_APIFY_API_TOKEN>"
      }
    }
  }
}
```

### Cursor (`.cursor/mcp.json`)
```json
{
  "mcpServers": {
    "ats-delta": {
      "url": "https://<your-apify-username>--ats-delta-mcp.apify.actor/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_APIFY_API_TOKEN>"
      }
    }
  }
}
```

### Windsurf (`~/.codeium/windsurf/mcp_config.json`)
```json
{
  "mcpServers": {
    "ats-delta": {
      "serverUrl": "https://<your-apify-username>--ats-delta-mcp.apify.actor/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_APIFY_API_TOKEN>"
      }
    }
  }
}
```

---

## Local Development & Verification

Requires **Python 3.10+** with **zero third-party pip packages**:

```bash
# Run the full local end-to-end verification suite
python3 test_e2e.py

# Or run the Standby HTTP server directly on localhost:4321
ACTOR_WEB_SERVER_PORT=4321 python3 server.py
```

---

## Links & Ecosystem
- **AI Agent Skills & Benchmarks**: [https://stack.travisbow.com/skills/](https://stack.travisbow.com/skills/)
- **Creator Catalog on Agensi**: [https://www.agensi.io/r/KANYEBOW?to=/creators/kanye-bow&utm_source=apify](https://www.agensi.io/r/KANYEBOW?to=/creators/kanye-bow&utm_source=apify)
- **Compliance & Ethics**: Direct reads of official public ATS JSON APIs only; automatic email/phone PII redaction; zero full-body copyrighted JD redistribution; respectful per-ATS rate limiting and `304 Not Modified` caching.
