# ATS/DELTA — Zero-Proxy Global Tech Hiring & Tech-Stack Intelligence Terminal

[![License: MIT](https://img.shields.io/badge/License-MIT-orange.svg)](LICENSE)
[![Python 3.10+ Stdlib Only](https://img.shields.io/badge/Python-3.10%2B%20Zero--Deps-blue.svg)](#quick-start-30-seconds)
[![Proxy Cost: $0](https://img.shields.io/badge/Proxy%20Cost-%240-brightgreen.svg)](#design-principles)
[![PII Leaks: 0](https://img.shields.io/badge/Recruiter%20PII-0%20Stored-brightgreen.svg)](#ethics--attribution)

> **Polled 1,358 live employer job boards across Greenhouse, SmartRecruiters, Lever, and Ashby — 168,753 active roles, 32,722 transparent USD salary bands, `$0` residential proxies, `0` login cookies, `0` PII stored.**

[**Live Interactive Demo**](https://ats-delta-terminal.kanyewestbow.workers.dev) · [**中文说明 (README_CN)**](README_CN.md) · [**Quick Start**](#quick-start-30-seconds) · [**MCP Server**](#use-as-an-mcp-server) · [**Work With Me**](#connect--custom-projects)

![ATS/DELTA Obsidian Terminal Preview](assets/preview-dark.png)

---

## Why I Open-Sourced This

Most hiring-data tools charge hundreds of dollars a month just to repackage public job boards behind fragile LinkedIn scrapers.

**ATS/DELTA** takes a radically simpler, `$0`-cost approach: it talks directly to the **official, public, unauthenticated JSON endpoints** of the 4 largest tech ATS platforms (**Greenhouse, Ashby, Lever, and SmartRecruiters**), normalizes compensation into annualized USD, tracks real-time diffs (**6 Delta signals**), and renders a fast static intelligence terminal — all using **pure Python standard library (zero `pip install` needed)**.

If it saves you a weekend of scraping headaches or helps your team benchmark salaries, hiring velocity, or B2B buying intent — enjoy it for free.

---

## Snapshot Highlights (1,358 Active Companies · 168,753 Live Roles)

From the bundled snapshot (`terminal/dist/data.json`, polled from public ATS endpoints with `0` HTTP 403/429 errors):

| Signal | Live Result | Why It Matters |
| :--- | :--- | :--- |
| **Claude vs. OpenAI (Employer Breadth)** | **363 vs. 145 companies (`2.50×`)** | 249 employers mention Claude without OpenAI; 114 mention both; only 31 mention OpenAI exclusively. |
| **MCP vs. Rust (Employer Adoption)** | **218 vs. 196 companies (`+22`)** | Model Context Protocol already outpaces Rust in distinct hiring employers — median disclosed pay: **`$214,850`**. |
| **Agent vs. LLM Roles** | **529 vs. 398 companies (`+131`)** | 39.0% of all tracked employers are actively hiring for Agent systems (4,529 roles, median **`$214,550`**). |
| **Transparent USD Annual Pay** | **32,722 roles (`19.4%`)** | **P25 `$98.5K` · Median `$157.5K` · P75 `$210K` · P90 `$265K`** (`13,920` roles reach `$200K+` ceiling). |
| **B2B Buying-Intent Signals** | **3,859 roles · 504 companies** | Auto-tags **Compliance Push** (342 cos), **AI Infra Buildout** (304 cos), **First Security Hire** (112 cos), **Data Migration** (5 cos). |

<p align="center">
  <img src="assets/card-claude-vs-openai.png" alt="Claude vs OpenAI and MCP vs Rust" width="49%" />
  <img src="assets/card-usd-salary.png" alt="Transparent USD Annual Salary Distribution" width="49%" />
</p>

---

## What's Inside

```text
ats-delta/
├── ats_delta_engine.py       # Pure-stdlib multi-ATS poller, FX salary normalizer & 6-field Delta engine (SQLite WAL + FTS5)
├── discover_slugs.py         # Zero-proxy ATS board slug discovery (YC-OSS, SimplifyJobs, CC BY 4.0 boards.csv, optional Common Crawl)
├── ats_delta_mcp_server.py   # Zero-dependency stdio MCP server (4 read-only tools, hard-capped at 25 rows/call)
├── terminal/
│   ├── build_terminal.py     # Exports SQLite snapshot into static terminal JSON with hard zero-email PII assertion
│   └── dist/                 # Ready-to-open interactive terminal (Obsidian/Paper themes, 16:9 share cards, company explorer)
└── assets/                   # Preview screenshots & 16:9 insight cards
```

### 6 Core Delta Signals Tracked Locally
1. `first_seen_at` — true first observation timestamp (never overwritten).
2. `days_open` vs. `source_age_days` — distinguishes observed listing lifetime from ATS published age (flags 60d+ stale/ghost postings).
3. `repost_count` — detects roles closed for ≥3 days and reopened/reposted (urgent backfill signal).
4. `salary_min_usd` / `salary_max_usd` / `salary_band_delta` — normalizes multi-currency & hourly pay to annualized USD and tracks band raises/cuts.
5. `tech_stack_delta` — flags newly introduced tools/frameworks compared to each company's historical hiring baseline.
6. `intent_tags` & `visa_sponsor_verified` — extracts B2B buying-intent triggers and tiered visa sponsorship indicators.

---

## Quick Start (30 Seconds)

Requires **Python 3.10+**. No third-party packages, no API keys, no proxies.

### 1. Open the Included Interactive Terminal Right Away

```bash
git clone https://github.com/HSG020/ats-delta.git
cd ats-delta
python3 -m http.server 8080 --directory terminal/dist
```

Then open `http://localhost:8080` in your browser to explore all **1,358 companies / 168,753 roles** (supports **Obsidian / Paper** themes, instant search, tech-stack heat matrix, and **16:9 insight card export**).

### 2. Run Your Own Live `$0`-Proxy Crawl

```bash
# Quick test: poll the 83 built-in high-signal tech seed companies (~15-30 seconds)
python3 ats_delta_engine.py

# Scale up: discover 4,000+ public ATS company slugs from open registries
python3 discover_slugs.py

# Stratified polite batch poll + JSONL export
python3 ats_delta_engine.py --from-db --max-companies 300 --export-jsonl exports/active_jobs.jsonl

# Rebuild the interactive static terminal from your freshly polled SQLite DB
python3 terminal/build_terminal.py
```

---

## Use as an MCP Server

Connect your local ATS-Delta SQLite database directly to **Claude Desktop, Cursor, Codex, or Antigravity** via zero-dependency JSON-RPC stdio MCP (hard-capped at 25 rows/call to protect your context window):

```json
{
  "mcpServers": {
    "ats-delta": {
      "command": "python3",
      "args": ["/absolute/path/to/ats-delta/ats_delta_mcp_server.py"],
      "env": {
        "ATS_DELTA_DB": "/absolute/path/to/ats-delta/ats_delta.sqlite3"
      }
    }
  }
}
```

Exposed read-only tools:
- `search_ats_jobs` — FTS5 full-text search with `company`, `tech_stack`, `remote_only`, and `min_salary` filters
- `get_tech_stack_ranking` — cross-company hiring demand aggregation
- `get_company_hiring_pulse` — single-company open roles, remote ratio, salary transparency & stack profile
- `get_recent_delta_events` — newly opened, reopened, closed, or salary-adjusted roles

---

## Ethics & Attribution

- **Zero proxies, zero cookies, zero login bypass**: respects HTTP `ETag` / `If-Modified-Since` (`304`), honors `429 Retry-After`, and immediately skips `403`.
- **Zero recruiter PII**: emails and phone numbers are stripped before serialization (`build_terminal.py` enforces a hard assertion that zero emails exist in `data.json`).
- **No copyrighted JD bodies stored**: only factual metadata, extracted technical/intent signals, normalized salary figures, and direct official employer apply URLs are retained.
- **Public dataset attributions**: candidate board discovery integrates public indexes from [YC-OSS](https://github.com/yc-oss/api), [SimplifyJobs](https://github.com/SimplifyJobs), and [storesignalhq/ats-job-boards](https://github.com/storesignalhq/ats-job-boards) (CC BY 4.0).

---

<!-- CONTACT:START -->
## Connect & Custom Projects

I open-source practical everyday tools freely so more builders can ship faster — while focusing my studio work on high-leverage custom builds: **AI workflow & agent systems, executive data cockpits, B2B product demo films, and interactive 3D/WebAR showcases**.

If this repo helped you, drop a ⭐ — and if you have a real business problem worth solving together, reach out anytime:

- **X / Twitter**: [@shbow77](https://x.com/shbow77) *(daily open-source drops, live build breakdowns & AI experiments)*
- **WeChat (微信)**: `DMTGAI20` *(note your project or "GitHub" when adding)*
- **Telegram**: [@kanyebow](https://t.me/kanyebow)
- **WhatsApp**: `@kanyebow`
- **Business Email**: [kanye@studio.kanyebow.com](mailto:kanye@studio.kanyebow.com)
- **Website & Portfolio**: [kanyebow.com](https://kanyebow.com) · [travisbow.com](https://travisbow.com)
- **390 Live Interactive Demos**: [demo.kanyebow.com](https://demo.kanyebow.com)
- **Ready-to-Install AI Agent Skills (Agensi.io)**: [Browse all 16 live skills (3 Free + 13 Paid) & 4 bundles](https://www.agensi.io/r/KANYEBOW?to=/creators/kanye-bow&utm_source=github)
- **Skills Comparison Hub & `llms.txt`**: [stack.travisbow.com/skills/](https://stack.travisbow.com/skills/) · [llms.txt](https://stack.travisbow.com/llms.txt)
- **Case Studies & Showreel**: [stack.travisbow.com/cases](https://stack.travisbow.com/cases)
- **中文自媒体通道**：微信公众号「**破维新境**」（回复 `开发` / `合作` / `学习` / `清单`）｜视频号「**黑士怪**」｜小红书「**小黑挖金机**」
<!-- CONTACT:END -->
---

## License

Released under the [MIT License](LICENSE). Use it, fork it, ship with it.
