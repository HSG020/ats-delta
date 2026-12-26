/* ==========================================================================
   ATS/DELTA Intelligence Terminal
   Zero-dependency reactive vanilla JS powered by real dist/data.json
   ========================================================================== */

(() => {
  "use strict";

  const QUICK_TECHS = ["agent", "claude", "openai", "mcp", "rust", "llm", "python", "snowflake", "kubernetes", "terraform", "dbt", "gemini"];
  const MATRIX_TECHS = ["agent", "llm", "claude", "openai", "mcp", "rust", "python", "kubernetes", "snowflake", "rag", "dbt", "gemini"];

  const INTENT_LABELS = {
    ai_infra_buildout: "AI 基建扩建",
    compliance_push: "合规审计推进",
    first_security_hire: "首位安全官招募",
    data_migration: "数据架构迁移",
  };

  const ATS_LABELS = {
    greenhouse: "Greenhouse",
    smartrecruiters: "SmartRecruiters",
    lever: "Lever",
    ashby: "Ashby",
  };

  const REMOTE_LABELS = {
    global: "全球远程",
    us_only: "北美远程",
    eu_only: "欧洲远程",
    remote_unspecified: "远程",
    hybrid: "混合办公",
    onsite: "现场办公",
  };

  const SORT_OPTIONS = {
    companies: [
      { value: "jobs", label: "排序: 在招岗数" },
      { value: "sal_200k", label: "排序: ≥$200K 岗位数" },
      { value: "max_usd", label: "排序: 最高透明年薪" },
      { value: "remote_pct", label: "排序: 远程占比" },
      { value: "intent_jobs", label: "排序: 采购意图触发数" },
      { value: "tech_count", label: "排序: 技术栈广度" },
      { value: "name", label: "排序: 企业名称 A-Z" },
    ],
    roles: [
      { value: "max_usd", label: "排序: 最高折算年薪" },
      { value: "min_usd", label: "排序: 薪资下限" },
      { value: "age_asc", label: "排序: 最新发布" },
      { value: "company", label: "排序: 企业名称 A-Z" },
    ],
    matrix: [
      { value: "jobs", label: "排序: 在招岗数" },
      { value: "tech_count", label: "排序: 技术栈广度" },
      { value: "intent_jobs", label: "排序: 采购意图触发数" },
    ],
  };

  const state = {
    data: null,
    theme: localStorage.getItem("ats_delta_theme") || "obsidian",
    perspective: localStorage.getItem("ats_delta_perspective") || "geek",
    view: "companies",
    techCat: "all",
    query: "",
    ats: "all",
    tech: null,
    intent: null,
    flags: {
      remote: false,
      highsal: false,
      intent: false,
      delta: false,
    },
    sortBy: "jobs",
    showAllCompanies: false,
    xcardAngle: "contrarian",
    xcardTheme: "obsidian",
    ammoTab: "mcp",
    roleIndex: new Map(),
    companyIndex: new Map(),
  };

  // DOM helper
  const $ = (sel) => document.querySelector(sel);
  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const fmtInt = (n) => Number(n || 0).toLocaleString("en-US");
  const fmtUsdK = (n) => {
    const v = Number(n || 0);
    if (!v) return "-";
    if (v >= 1000000) return `$${(v / 1000000).toFixed(2).replace(/\.00$/, "")}M`;
    if (v >= 1000) return `$${(v / 1000).toFixed(v % 1000 === 0 ? 0 : 1)}K`;
    return `$${fmtInt(v)}`;
  };
  const fmtSalaryRange = (minUsd, maxUsd) => {
    if (minUsd > 0 && maxUsd > 0) return `${fmtUsdK(minUsd)}-${fmtUsdK(maxUsd)}`;
    if (maxUsd > 0) return fmtUsdK(maxUsd);
    if (minUsd > 0) return `${fmtUsdK(minUsd)}+`;
    return "-";
  };

  let toastTimer = null;
  function showToast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.hidden = true;
    }, 2100);
  }

  function applyTheme(theme) {
    state.theme = theme === "paper" ? "paper" : "obsidian";
    document.documentElement.setAttribute("data-theme", state.theme);
    localStorage.setItem("ats_delta_theme", state.theme);
    document.querySelectorAll("#theme-toggle .seg-btn").forEach((btn) => {
      const active = btn.dataset.theme === state.theme;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }

  function applyPerspective(p) {
    state.perspective = p === "boss" ? "boss" : "geek";
    document.documentElement.setAttribute("data-perspective", state.perspective);
    localStorage.setItem("ats_delta_perspective", state.perspective);
    const band = $("#exec-band");
    band.setAttribute("aria-hidden", String(state.perspective !== "boss"));
    document.querySelectorAll("#perspective-toggle .seg-btn").forEach((btn) => {
      const active = btn.dataset.perspective === state.perspective;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
    });

    if (state.data) {
      const s = state.data.summary;
      if (state.perspective === "boss") {
        $("#main-title").textContent = "企业招聘情报与决策示范台";
        $("#main-subtitle").textContent = `同一套流水线已把 ${fmtInt(s.pool_companies)} 家杂乱线索转化为 ${fmtInt(s.active_jobs)} 条结构化在招情报，零代理费、零邮箱泄露，可直接作为行业客户交付标杆。`;
      } else {
        $("#main-title").textContent = "全球直投招聘与技术栈脉搏";
        $("#main-subtitle").textContent = "直连 Greenhouse、SmartRecruiters、Lever 与 Ashby 官方公开 JSON 端点，实时聚合技术栈渗透、透明美元年薪与 B2B 采购意图信号。";
      }
    }
  }

  function syncSortOptions() {
    const sel = $("#sort-select");
    const opts = SORT_OPTIONS[state.view] || SORT_OPTIONS.companies;
    sel.innerHTML = opts.map((o) => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join("");
    if (!opts.some((o) => o.value === state.sortBy)) {
      state.sortBy = opts[0].value;
    }
    sel.value = state.sortBy;
  }

  function renderSummary() {
    const { meta, summary } = state.data;
    $("#topbar-meta").textContent = `${fmtInt(summary.active_companies)} 企业 · ${fmtInt(summary.active_jobs)} 在招情报`;
    $("#snapshot-date").textContent = (meta.polled_at_max || meta.generated_at).slice(0, 10);
    $("#pii-check").textContent = `${meta.pii_email_count} 泄露`;
    $("#kpi-companies").textContent = fmtInt(summary.active_companies);
    $("#kpi-companies-sub").textContent = `线索池 ${fmtInt(summary.pool_companies)} · 意图 ${fmtInt(summary.intent_companies)} 家`;
    $("#kpi-jobs").textContent = fmtInt(summary.active_jobs);
    $("#kpi-jobs-sub").textContent = `远程 ${fmtInt(summary.remote_jobs)} 条 (${summary.remote_pct.toFixed(1)}%)`;
    $("#kpi-salary").textContent = fmtInt(summary.usd_salary_jobs);
    $("#kpi-salary-sub").textContent = `中位 ${fmtUsdK(summary.salary_median_usd)} · ≥$200K ${fmtInt(summary.high_salary_max_200k)}`;
    $("#kpi-intent").textContent = fmtInt(summary.intent_jobs);
    const ib = new Map(state.data.intent_breakdown.map((x) => [x.key, x.jobs]));
    $("#kpi-intent-sub").textContent = `AI ${fmtInt(ib.get("ai_infra_buildout"))} · 合规 ${fmtInt(ib.get("compliance_push"))} · 安全 ${fmtInt(ib.get("first_security_hire"))}`;
    $("#sal-percentiles").textContent = `P50 ${fmtUsdK(summary.salary_median_usd)} · P90 ${fmtUsdK(summary.salary_p90_usd)}`;
    $("#footer-delta-note").textContent = `${fmtInt(summary.delta_jobs)} 条岗位检出技术栈新增变化`;
  }

  function renderShowdown() {
    const { comparisons, spotlight, summary } = state.data;
    const totalCos = summary.active_companies;
    const items = [
      {
        cmp: comparisons.agent_vs_llm,
        headline: "Agent 系统渗透率 vs LLM 基础岗",
        badge: `+${comparisons.agent_vs_llm.diff} 家领先`,
        note: `样本中 ${((comparisons.agent_vs_llm.a_total * 100) / totalCos).toFixed(1)}% 企业正在招 Agent 相关岗位，比泛 LLM 需求更靠前。`,
      },
      {
        cmp: comparisons.claude_vs_openai,
        headline: "Claude vs OpenAI 雇主渗透面",
        badge: `${comparisons.claude_vs_openai.ratio.toFixed(2)}× 覆盖差`,
        note: `OpenAI 提及岗位总数 ${fmtInt(comparisons.claude_vs_openai.b_jobs)} 条高于 Claude 的 ${fmtInt(comparisons.claude_vs_openai.a_jobs)} 条，呈现少数大厂重仓与广泛中腰部普及的剪刀差。`,
      },
      {
        cmp: comparisons.mcp_vs_rust,
        headline: "MCP 协议 vs Rust 系统语言",
        badge: `+${comparisons.mcp_vs_rust.diff} 家反超`,
        note: `诞生时间远短于 Rust 的上下文协议标准，已在 ${comparisons.mcp_vs_rust.a_total} 家公司出现招聘要求，其中 ${comparisons.mcp_vs_rust.both} 家同时招 Rust。`,
      },
    ];

    $("#showdown-list").innerHTML = items
      .map(({ cmp, headline, badge, note }) => {
        const maxVal = Math.max(cmp.a_total, cmp.b_total, 1);
        const wA = ((cmp.a_total / maxVal) * 100).toFixed(1);
        const wB = ((cmp.b_total / maxVal) * 100).toFixed(1);
        const ovA = ((cmp.a_only / cmp.union) * 100).toFixed(1);
        const ovBoth = ((cmp.both / cmp.union) * 100).toFixed(1);
        const ovB = ((cmp.b_only / cmp.union) * 100).toFixed(1);
        const aActive = state.tech === cmp.a ? " is-selected" : "";
        const bActive = state.tech === cmp.b ? " is-selected" : "";
        return `
          <div class="showdown-item">
            <div class="showdown-top">
              <span class="showdown-pair">${esc(headline)}</span>
              <span class="showdown-ratio">${esc(badge)}</span>
            </div>
            <button type="button" class="compare-bar-row${aActive}" data-set-tech="${esc(cmp.a)}">
              <span class="cb-label">${esc(cmp.a_label)}</span>
              <span class="cb-track"><span class="cb-fill cb-fill-a" style="width:${wA}%;display:block"></span></span>
              <span class="cb-val"><strong>${cmp.a_total}</strong> 家 · ${((cmp.a_total * 100) / totalCos).toFixed(0)}%</span>
            </button>
            <button type="button" class="compare-bar-row${bActive}" data-set-tech="${esc(cmp.b)}">
              <span class="cb-label">${esc(cmp.b_label)}</span>
              <span class="cb-track"><span class="cb-fill cb-fill-b" style="width:${wB}%;display:block"></span></span>
              <span class="cb-val"><strong>${cmp.b_total}</strong> 家 · ${((cmp.b_total * 100) / totalCos).toFixed(0)}%</span>
            </button>
            <div class="overlap-wrap" aria-label="交集拆分">
              <div class="overlap-bar">
                <div class="ov-seg ov-a" style="width:${ovA}%"></div>
                <div class="ov-seg ov-both" style="width:${ovBoth}%"></div>
                <div class="ov-seg ov-b" style="width:${ovB}%"></div>
              </div>
              <div class="overlap-legend">
                <span>仅 ${esc(cmp.a_label)} ${cmp.a_only}</span>
                <span>共用 ${cmp.both}</span>
                <span>仅 ${esc(cmp.b_label)} ${cmp.b_only}</span>
              </div>
            </div>
            <p class="showdown-insight">${esc(note)}</p>
          </div>
        `;
      })
      .join("");

    const spotKeys = ["gemini", "cuda", "clickhouse", "duckdb"];
    $("#spotlight-strip").innerHTML = spotKeys
      .map((k) => {
        const sp = spotlight[k];
        if (!sp) return "";
        const active = state.tech === k ? " is-active" : "";
        return `
          <button type="button" class="spot-cell${active}" data-set-tech="${esc(k)}">
            <span class="spot-name">${esc(sp.label)}</span>
            <span class="spot-num">${sp.companies} 家</span>
          </button>
        `;
      })
      .join("");
  }

  function renderTop25() {
    const list = state.data.top25_tech;
    const maxCos = list[0]?.companies || 1;
    const catMap = {
      all: () => true,
      ai: (t) => t.category === "ai",
      lang: (t) => t.category === "lang",
      data: (t) => t.category === "data" || t.category === "biz",
      infra: (t) => t.category === "infra" || t.category === "sec",
    };
    const rows = list.filter(catMap[state.techCat] || catMap.all);

    $("#top25-bars").innerHTML = rows
      .map((t) => {
        const pctWidth = ((t.companies / maxCos) * 100).toFixed(1);
        const cls = ["t25-row"];
        if (t.category === "ai") cls.push("is-ai");
        if (state.tech === t.key) cls.push("is-active");
        return `
          <button type="button" class="${cls.join(" ")}" data-set-tech="${esc(t.key)}" title="${esc(t.label)}: ${t.companies} 家企业 / ${fmtInt(t.jobs)} 条岗位">
            <span class="t25-rank">${String(t.rank).padStart(2, "0")}</span>
            <span class="t25-name">${esc(t.label)}</span>
            <span class="t25-track"><span class="t25-fill" style="width:${pctWidth}%;display:block"></span></span>
            <span class="t25-num">${t.companies}</span>
            <span class="t25-pct">${t.share_pct.toFixed(1)}%</span>
          </button>
        `;
      })
      .join("");
  }

  function renderSalaryHistogram() {
    const bins = state.data.salary_histogram;
    const maxCount = Math.max(...bins.map((b) => b.count), 1);
    const W = 380;
    const H = 144;
    const padL = 6;
    const padR = 6;
    const padT = 30;
    const padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const step = plotW / bins.length;
    const barW = step - 6;

    const bars = bins
      .map((b, i) => {
        const h = Math.max(2, (b.count / maxCount) * plotH);
        const x = padL + i * step + 3;
        const y = padT + plotH - h;
        const isHigh = i >= 3; // >= $200K
        const fill = isHigh ? "var(--accent)" : "var(--slate-bar)";
        const shortLbl = b.id.replace("100-149K", "100K").replace("150-199K", "150K").replace("200-249K", "200K").replace("250-299K", "250K").replace("300-399K", "300K").replace("400-499K", "400K");
        return `
          <g>
            <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" fill="${fill}" opacity="${isHigh ? "0.92" : "0.78"}"/>
            <text x="${(x + barW / 2).toFixed(1)}" y="${(y - 4).toFixed(1)}" text-anchor="middle" fill="var(--ink-2)" font-size="9.5" font-family="var(--font-mono)">${b.count > 999 ? (b.count / 1000).toFixed(1) + "k" : b.count}</text>
            <text x="${(x + barW / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="var(--ink-3)" font-size="9.5" font-family="var(--font-mono)">${esc(shortLbl)}</text>
          </g>
        `;
      })
      .join("");

    // Dashed marker around P50 ($176.5K inside bin index 2), placed cleanly above bar labels
    const medianX = padL + 2.53 * step;
    $("#salary-histogram").innerHTML = `
      <svg class="hist-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="美元年薪天花板分布直方图">
        <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="var(--line-strong)" stroke-width="1"/>
        ${bars}
        <line x1="${medianX.toFixed(1)}" y1="14" x2="${medianX.toFixed(1)}" y2="${padT + plotH}" stroke="var(--ok)" stroke-width="1.2" stroke-dasharray="3 2"/>
        <text x="${medianX.toFixed(1)}" y="10" text-anchor="middle" fill="var(--ok)" font-size="9.5" font-family="var(--font-mono)" font-weight="600">P50 ${fmtUsdK(state.data.summary.salary_median_usd)}</text>
      </svg>
    `;
  }

  function renderAtsBreakdown() {
    const atsList = state.data.ats_breakdown;
    $("#ats-stack-bar").innerHTML = atsList
      .map(
        (a) =>
          `<button type="button" class="ats-seg ats-seg-${esc(a.key)}" style="width:${a.share_pct}%" data-set-ats="${esc(a.key)}" title="${esc(a.label)} ${a.share_pct}%"></button>`
      )
      .join("");

    const swatchVar = {
      greenhouse: "var(--accent)",
      smartrecruiters: "var(--ink-2)",
      lever: "var(--ok)",
      ashby: "var(--slate-bar)",
    };

    $("#ats-list").innerHTML = atsList
      .map((a) => {
        const active = state.ats === a.key ? " is-active" : "";
        return `
          <button type="button" class="struct-row${active}" data-set-ats="${esc(a.key)}">
            <span class="struct-swatch" style="background:${swatchVar[a.key]}"></span>
            <span class="struct-name">${esc(a.label)} <span class="cell-sub" style="display:inline">(${a.companies} 家)</span></span>
            <span class="struct-val">${fmtInt(a.jobs)}</span>
            <span class="struct-sub">${a.share_pct}%</span>
          </button>
        `;
      })
      .join("");
  }

  function renderIntentBreakdown() {
    const list = state.data.intent_breakdown;
    const maxJobs = Math.max(...list.map((i) => i.jobs), 1);
    $("#intent-list").innerHTML = list
      .map((item) => {
        const pct = Math.max(2, (item.jobs / maxJobs) * 100).toFixed(1);
        const active = state.intent === item.key ? " is-active" : "";
        return `
          <button type="button" class="intent-row${active}" data-set-intent="${esc(item.key)}">
            <div class="intent-top">
              <span class="intent-name">${esc(item.label)}</span>
              <span class="intent-count">${fmtInt(item.jobs)} 岗 · ${item.companies} 家</span>
            </div>
            <div class="intent-track"><div class="intent-fill" style="width:${pct}%"></div></div>
            <div class="intent-buyer">切入产品: ${esc(item.buyer)}</div>
          </button>
        `;
      })
      .join("");
  }

  function renderQuickTechChips() {
    const keys = [...QUICK_TECHS];
    if (state.tech && !keys.includes(state.tech)) {
      keys.unshift(state.tech);
    }
    const labelLookup = new Map(state.data.top25_tech.map((t) => [t.key, t.label]));
    Object.entries(state.data.spotlight).forEach(([k, v]) => labelLookup.set(k, v.label));

    $("#tech-chips").innerHTML = keys
      .map((k) => {
        const lbl = labelLookup.get(k) || k;
        const active = state.tech === k ? " is-active" : "";
        return `<button type="button" class="tech-chip${active}" data-set-tech="${esc(k)}" aria-pressed="${state.tech === k}">${esc(lbl)}</button>`;
      })
      .join("");
  }

  function getFilteredCompanies() {
    const q = state.query.trim().toLowerCase();
    return state.data.companies
      .filter((c) => {
        if (state.ats !== "all" && c.ats !== state.ats) return false;
        if (state.tech && !(c.tech_map && c.tech_map[state.tech] > 0) && !c.tech.includes(state.tech)) return false;
        if (state.intent && !c.intents.includes(state.intent)) return false;
        if (state.flags.remote && c.remote <= 0) return false;
        if (state.flags.highsal && c.sal_200k <= 0) return false;
        if (state.flags.intent && c.intent_jobs <= 0) return false;
        if (state.flags.delta && c.delta_jobs <= 0) return false;
        if (q) {
          const hay = `${c.name} ${c.slug} ${c.ats} ${c.region} ${c.tech.join(" ")} ${c.intents.join(" ")} ${c.deltas.join(" ")}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      })
      .sort((a, b) => {
        if (state.sortBy === "name") return a.name.localeCompare(b.name);
        if (state.sortBy === "remote_pct") return b.remote_pct - a.remote_pct || b.remote - a.remote;
        if (state.sortBy === "sal_200k") return b.sal_200k - a.sal_200k || b.max_usd - a.max_usd;
        if (state.sortBy === "max_usd") return b.max_usd - a.max_usd || b.sal_200k - a.sal_200k;
        if (state.sortBy === "intent_jobs") return b.intent_jobs - a.intent_jobs || b.jobs - a.jobs;
        if (state.sortBy === "tech_count") return b.tech_count - a.tech_count || b.jobs - a.jobs;
        return b.jobs - a.jobs;
      });
  }

  function getFilteredRoles() {
    const q = state.query.trim().toLowerCase();
    return state.data.roles
      .filter((r) => {
        if (state.ats !== "all" && r.ats !== state.ats) return false;
        if (state.tech && !r.tech.includes(state.tech)) return false;
        if (state.intent && !r.intent.includes(state.intent)) return false;
        if (state.flags.remote && !r.remote) return false;
        if (state.flags.highsal && r.max_usd < 200000) return false;
        if (state.flags.intent && r.intent.length === 0) return false;
        if (state.flags.delta && r.delta.length === 0) return false;
        if (q) {
          const hay = `${r.company} ${r.slug} ${r.title} ${r.dept} ${r.location} ${r.tech.join(" ")} ${r.intent.join(" ")} ${r.delta.join(" ")}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      })
      .sort((a, b) => {
        if (state.sortBy === "min_usd") return b.min_usd - a.min_usd || b.max_usd - a.max_usd;
        if (state.sortBy === "age_asc") return (a.age_d ?? 999) - (b.age_d ?? 999) || b.max_usd - a.max_usd;
        if (state.sortBy === "company") return a.company.localeCompare(b.company);
        return b.max_usd - a.max_usd || b.min_usd - a.min_usd;
      });
  }

  function hasActiveFilter() {
    return (
      Boolean(state.query.trim()) ||
      state.ats !== "all" ||
      Boolean(state.tech) ||
      Boolean(state.intent) ||
      Object.values(state.flags).some(Boolean)
    );
  }

  function renderExplorer() {
    const cos = getFilteredCompanies();
    const roles = getFilteredRoles();
    const totalJobsInCos = cos.reduce((acc, c) => acc + c.jobs, 0);

    $("#count-companies").textContent = String(cos.length);
    $("#count-roles").textContent = String(roles.length);
    $("#reset-filters").hidden = !hasActiveFilter();

    if (state.view === "roles") {
      $("#filter-summary").textContent = `命中 ${roles.length} 条精选样本`;
    } else {
      $("#filter-summary").textContent = `${cos.length} 家企业 · ${fmtInt(totalJobsInCos)} 条在招`;
    }

    // Update toggle buttons active state
    document.querySelectorAll("#quick-toggles .chip-toggle").forEach((b) => {
      const on = Boolean(state.flags[b.dataset.flag]);
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-pressed", String(on));
    });
    $("#ats-select").value = state.ats;

    // Show/hide view panels
    $("#view-companies").hidden = state.view !== "companies";
    $("#view-roles").hidden = state.view !== "roles";
    $("#view-matrix").hidden = state.view !== "matrix";

    // Render Companies Table
    const maxJobs = Math.max(...state.data.companies.map((c) => c.jobs), 1);
    const limit = state.showAllCompanies || hasActiveFilter() ? cos.length : Math.min(32, cos.length);
    const shownCos = cos.slice(0, limit);

    if (shownCos.length === 0) {
      $("#companies-tbody").innerHTML = `<tr><td colspan="8" class="empty-state">当前筛选条件下暂无匹配企业，请尝试清空关键词或放宽条件。</td></tr>`;
    } else {
      $("#companies-tbody").innerHTML = shownCos
        .map((c) => {
          const barPct = Math.max(2, (c.jobs / maxJobs) * 100).toFixed(1);
          const intentHtml = c.intents.length
            ? c.intents
                .slice(0, 2)
                .map((it) => `<span class="text-intent">${esc(INTENT_LABELS[it] || it)}</span>`)
                .join("")
            : `<span class="cell-sub">-</span>`;
          const techHtml = c.tech.length
            ? c.tech
                .slice(0, 5)
                .map((t) => `<span class="text-sig${state.tech === t ? " is-match" : ""}">${esc(t)}</span>`)
                .join("")
            : `<span class="cell-sub">-</span>`;
          const salHtml = c.sal_jobs > 0
            ? `<div class="cell-sal-max">${fmtUsdK(c.max_usd)}</div><div class="cell-sal-sub">${fmtInt(c.sal_jobs)} 条公开</div>`
            : `<span class="cell-sub">未公开</span>`;

          return `
            <tr class="is-clickable" data-company-id="${esc(c.id)}">
              <td class="col-company">
                <span class="cell-company-name">${esc(c.name)}</span>
                <span class="cell-sub">${esc(c.slug)} · ${c.tier === "hot" ? "热档" : "温档"} · ${esc(c.region.toUpperCase())}</span>
              </td>
              <td class="cell-ats">${esc(ATS_LABELS[c.ats] || c.ats)}</td>
              <td class="col-num">
                <div class="inline-metric">
                  <span class="cell-primary-num">${fmtInt(c.jobs)}</span>
                  <span class="inline-bar"><span style="width:${barPct}%"></span></span>
                </div>
              </td>
              <td class="col-num">
                <span class="cell-primary-num">${c.remote_pct.toFixed(1)}%</span>
                <div class="cell-sal-sub">${fmtInt(c.remote)} 岗</div>
              </td>
              <td class="col-num">${salHtml}</td>
              <td class="col-intent"><div class="cell-intent-list">${intentHtml}</div></td>
              <td class="col-tech"><div class="cell-tech-list">${techHtml}</div></td>
              <td class="col-num col-pub mono">${esc(c.latest_pub || "-")}</td>
            </tr>
          `;
        })
        .join("");
    }

    const moreNeeded = cos.length > limit;
    $("#companies-footer").innerHTML = `
      <span>当前显示 <span class="mono">${shownCos.length}</span> / <span class="mono">${cos.length}</span> 家企业（点击任意行查看企业招聘脉搏详情）</span>
      ${moreNeeded ? `<button type="button" class="tool-btn" id="expand-companies-btn">展开全部 ${cos.length} 家企业</button>` : ""}
    `;
    const expBtn = $("#expand-companies-btn");
    if (expBtn) {
      expBtn.addEventListener("click", () => {
        state.showAllCompanies = true;
        renderExplorer();
      });
    }

    // Render Curated Roles Table
    if (roles.length === 0) {
      $("#roles-tbody").innerHTML = `<tr><td colspan="7" class="empty-state">精选 120 条样本中暂无匹配岗位，可切回“企业脉搏索引”查看全量 1,358 家覆盖情况。</td></tr>`;
    } else {
      $("#roles-tbody").innerHTML = roles
        .map((r) => {
          const tags = [];
          r.intent.slice(0, 2).forEach((it) => tags.push(`<span class="text-intent">${esc(INTENT_LABELS[it] || it)}</span>`));
          r.delta.slice(0, 2).forEach((dt) => tags.push(`<span class="text-delta">+${esc(dt)}</span>`));
          const tagsHtml = tags.length ? tags.join("") : r.tech.slice(0, 3).map((t) => `<span class="text-sig">${esc(t)}</span>`).join("");
          return `
            <tr>
              <td class="col-role">
                <span class="cell-role-title">${esc(r.title)}</span>
                <span class="cell-sub">${esc(r.dept || "未分部门")}</span>
              </td>
              <td class="col-company">
                <button type="button" class="matrix-co-btn" data-company-id="${esc(r.ats + ":" + r.slug)}">${esc(r.company)}</button>
                <span class="cell-sub">${esc(ATS_LABELS[r.ats] || r.ats)}</span>
              </td>
              <td class="col-loc">
                <div>${esc(r.location || "-")}</div>
                <span class="cell-sub">${esc(REMOTE_LABELS[r.scope] || r.scope)}</span>
              </td>
              <td class="col-num">
                <div class="cell-sal-max">${fmtSalaryRange(r.min_usd, r.max_usd)}</div>
                <div class="cell-sal-sub">${esc(r.curr)}</div>
              </td>
              <td class="col-intent"><div class="cell-intent-list">${tagsHtml}</div></td>
              <td class="col-num mono">${r.age_d !== null ? `${r.age_d}d` : "-"}</td>
              <td class="col-num">
                <a class="ext-link" href="${esc(r.url)}" target="_blank" rel="noopener noreferrer" aria-label="打开 ${esc(r.company)} 原始直投岗位">↗</a>
              </td>
            </tr>
          `;
        })
        .join("");
    }
    $("#roles-footer").innerHTML = `<span>当前显示 <span class="mono">${roles.length}</span> / <span class="mono">${state.data.roles.length}</span> 条精选样本</span><span>全部直投链接均来自官方免登 ATS 页面</span>`;

    // Render Matrix Cross-Tab (Top 24 filtered companies × 12 key tech signals)
    const matCos = cos.slice(0, 24);
    const labelMap = new Map(state.data.top25_tech.map((t) => [t.key, t.label]));
    Object.entries(state.data.spotlight).forEach(([k, v]) => labelMap.set(k, v.label));
    if (matCos.length === 0) {
      $("#matrix-wrap").innerHTML = `<div class="empty-state">暂无匹配企业可生成矩阵视图。</div>`;
    } else {
      const thead = `
        <thead>
          <tr>
            <th class="matrix-co-col">企业 (前 24 家)</th>
            <th>总岗</th>
            ${MATRIX_TECHS.map(
              (tk) =>
                `<th><button type="button" class="matrix-th-btn${state.tech === tk ? " is-active" : ""}" data-set-tech="${esc(tk)}">${esc(labelMap.get(tk) || tk)}</button></th>`
            ).join("")}
          </tr>
        </thead>
      `;
      const tbody = matCos
        .map((c) => {
          const cells = MATRIX_TECHS.map((tk) => {
            const cnt = (c.tech_map && c.tech_map[tk]) || 0;
            let cls = "heat-cell";
            if (cnt >= 50) cls += " h4";
            else if (cnt >= 15) cls += " h3";
            else if (cnt >= 5) cls += " h2";
            else if (cnt >= 1) cls += " h1";
            return `<td class="${cls}">${cnt > 0 ? cnt : "·"}</td>`;
          }).join("");
          return `
            <tr>
              <td class="matrix-co-col"><button type="button" class="matrix-co-btn" data-company-id="${esc(c.id)}">${esc(c.name)}</button></td>
              <td class="mono">${fmtInt(c.jobs)}</td>
              ${cells}
            </tr>
          `;
        })
        .join("");
      $("#matrix-wrap").innerHTML = `<table class="matrix-table">${thead}<tbody>${tbody}</tbody></table>`;
    }
  }

  function renderXCard() {
    const card = $("#xcard");
    card.setAttribute("data-card-theme", state.xcardTheme);
    const { comparisons, summary, top25_tech, salary_histogram, meta } = state.data;
    const dateStr = (meta.polled_at_max || meta.generated_at).slice(0, 10);

    document.querySelectorAll("#xcard-angle-tabs .seg-btn").forEach((b) => {
      b.classList.toggle("is-active", b.dataset.angle === state.xcardAngle);
    });
    document.querySelectorAll("#xcard-theme-toggle .seg-btn").forEach((b) => {
      b.classList.toggle("is-active", b.dataset.cardTheme === state.xcardTheme);
    });

    if (state.xcardAngle === "contrarian") {
      const c1 = comparisons.claude_vs_openai;
      const c2 = comparisons.mcp_vs_rust;
      card.innerHTML = `
        <div class="xc-head">
          <div>
            <h3 class="xc-title">Direct-ATS Hiring Reality: Dec 2026</h3>
            <p class="xc-sub">Claude reaches 2.1× more employers than OpenAI; MCP already passes Rust in breadth.</p>
          </div>
          <div class="xc-index-badge">
            ${fmtInt(summary.active_companies)} Companies · ${fmtInt(summary.active_jobs)} Jobs<br>
            Greenhouse / Ashby / Lever / SR
          </div>
        </div>
        <div class="xc-body">
          <div class="xc-duel-grid">
            <div class="xc-duel-col">
              <div class="xc-big-ratio">${c1.ratio.toFixed(2)}×</div>
              <div class="xc-duel-label">Claude breadth vs OpenAI across active boards</div>
              <div class="xc-bars">
                <div class="xc-bar-row">
                  <span class="xc-bar-name">Claude</span>
                  <div class="xc-bar-track"><div class="xc-bar-fill" style="width:100%;background:var(--xc-accent)"></div></div>
                  <span class="xc-bar-val">${c1.a_total} cos</span>
                </div>
                <div class="xc-bar-row">
                  <span class="xc-bar-name">OpenAI</span>
                  <div class="xc-bar-track"><div class="xc-bar-fill" style="width:${((c1.b_total / c1.a_total) * 100).toFixed(1)}%;background:var(--xc-muted-bar)"></div></div>
                  <span class="xc-bar-val">${c1.b_total} cos</span>
                </div>
              </div>
              <div class="xc-ov-note">${c1.a_only} Claude-only · ${c1.both} Both · ${c1.b_only} OpenAI-only<br>${fmtInt(c1.b_jobs)} OpenAI mentions vs ${fmtInt(c1.a_jobs)} Claude mentions</div>
            </div>
            <div class="xc-duel-col">
              <div class="xc-big-ratio">+${c2.diff} cos</div>
              <div class="xc-duel-label">MCP adoption already ahead of Rust</div>
              <div class="xc-bars">
                <div class="xc-bar-row">
                  <span class="xc-bar-name">MCP</span>
                  <div class="xc-bar-track"><div class="xc-bar-fill" style="width:100%;background:var(--xc-accent)"></div></div>
                  <span class="xc-bar-val">${c2.a_total} cos</span>
                </div>
                <div class="xc-bar-row">
                  <span class="xc-bar-name">Rust</span>
                  <div class="xc-bar-track"><div class="xc-bar-fill" style="width:${((c2.b_total / c2.a_total) * 100).toFixed(1)}%;background:var(--xc-muted-bar)"></div></div>
                  <span class="xc-bar-val">${c2.b_total} cos</span>
                </div>
              </div>
              <div class="xc-ov-note">${c2.a_only} MCP-only · ${c2.both} Both · ${c2.b_only} Rust-only<br>Agent leads all AI signals (${comparisons.agent_vs_llm.a_total} cos / 53.3%)</div>
            </div>
          </div>
        </div>
        <div class="xc-foot">
          <span>ATS/DELTA LIVE INDEX · $0 Residential Proxy · 0 Email PII</span>
          <span><span class="xc-handle">@shbow77</span> · ${esc(dateStr)}</span>
        </div>
      `;
    } else if (state.xcardAngle === "stack") {
      const top12 = top25_tech.slice(0, 12);
      const maxC = top12[0].companies;
      const rowsHtml = top12
        .map(
          (t) => `
          <div class="xc-stack-row">
            <span class="xc-stack-rank">${String(t.rank).padStart(2, "0")}</span>
            <span class="xc-stack-name">${esc(t.label)}</span>
            <div class="xc-stack-track"><div class="xc-stack-fill" style="width:${((t.companies / maxC) * 100).toFixed(1)}%;background:${t.category === "ai" ? "var(--xc-accent)" : "var(--xc-muted-bar)"}"></div></div>
            <span class="xc-stack-val">${t.companies} cos</span>
          </div>
        `
        )
        .join("");
      card.innerHTML = `
        <div class="xc-head">
          <div>
            <h3 class="xc-title">Top 12 Employer Tech Signals (n=${summary.active_companies})</h3>
            <p class="xc-sub">Ranked by distinct hiring companies across verified direct-ATS boards. Vermilion marks AI stack.</p>
          </div>
          <div class="xc-index-badge">${fmtInt(summary.active_jobs)} Active Roles<br>Zero Scraped Wrappers</div>
        </div>
        <div class="xc-body">
          <div class="xc-stack-grid">${rowsHtml}</div>
        </div>
        <div class="xc-foot">
          <span>ATS/DELTA LIVE INDEX · Agent ${comparisons.agent_vs_llm.a_total} / LLM ${comparisons.agent_vs_llm.b_total} / Claude ${comparisons.claude_vs_openai.a_total} / MCP ${comparisons.mcp_vs_rust.a_total}</span>
          <span><span class="xc-handle">@shbow77</span> · ${esc(dateStr)}</span>
        </div>
      `;
    } else {
      const maxCnt = Math.max(...salary_histogram.map((b) => b.count), 1);
      const W = 900;
      const H = 220;
      const step = 860 / salary_histogram.length;
      const barsSvg = salary_histogram
        .map((b, i) => {
          const bh = Math.max(4, (b.count / maxCnt) * 155);
          const x = 20 + i * step + 8;
          const y = 180 - bh;
          const fill = i >= 3 ? "var(--xc-accent)" : "var(--xc-muted-bar)";
          return `
            <g>
              <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${(step - 16).toFixed(1)}" height="${bh.toFixed(1)}" fill="${fill}"/>
              <text x="${(x + (step - 16) / 2).toFixed(1)}" y="${(y - 8).toFixed(1)}" text-anchor="middle" fill="var(--xc-ink)" font-size="14" font-family="var(--font-mono)" font-weight="600">${fmtInt(b.count)}</text>
              <text x="${(x + (step - 16) / 2).toFixed(1)}" y="206" text-anchor="middle" fill="var(--xc-ink-2)" font-size="13" font-family="var(--font-mono)">${esc(b.label)}</text>
            </g>
          `;
        })
        .join("");

      card.innerHTML = `
        <div class="xc-head">
          <div>
            <h3 class="xc-title">${fmtInt(summary.usd_salary_jobs)} Transparent USD Salary Bands</h3>
            <p class="xc-sub">Direct-ATS disclosed upper bounds, normalized to annual USD. ${fmtInt(summary.high_salary_max_200k)} roles clear $200K.</p>
          </div>
          <div class="xc-index-badge">${summary.usd_salary_pct}% Disclosure Rate<br>${fmtInt(summary.active_companies)} Companies</div>
        </div>
        <div class="xc-body">
          <div class="xc-comp-stats">
            <div><div class="xc-stat-lbl">P25 Midpoint</div><div class="xc-stat-val">${fmtUsdK(summary.salary_p25_usd)}</div></div>
            <div><div class="xc-stat-lbl">Median (P50)</div><div class="xc-stat-val" style="color:var(--xc-accent)">${fmtUsdK(summary.salary_median_usd)}</div></div>
            <div><div class="xc-stat-lbl">P75 Midpoint</div><div class="xc-stat-val">${fmtUsdK(summary.salary_p75_usd)}</div></div>
            <div><div class="xc-stat-lbl">P90 Midpoint</div><div class="xc-stat-val">${fmtUsdK(summary.salary_p90_usd)}</div></div>
          </div>
          <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">
            <line x1="20" y1="180" x2="880" y2="180" stroke="var(--xc-line)" stroke-width="1.5"/>
            ${barsSvg}
          </svg>
        </div>
        <div class="xc-foot">
          <span>ATS/DELTA LIVE INDEX · Verified Direct-to-Employer Postings</span>
          <span><span class="xc-handle">@shbow77</span> · ${esc(dateStr)}</span>
        </div>
      `;
    }
  }

  function renderAmmoDrawer() {
    document.querySelectorAll("#ammo-tabs .drawer-tab").forEach((t) => {
      t.classList.toggle("is-active", t.dataset.ammo === state.ammoTab);
    });

    const snippets = {
      mcp: {
        note: "直接挂载本机只读 SQLite WAL + FTS5 服务，内置 25 条硬返回上限以防 LLM 上下文爆炸。也可切换 Streamable HTTP 远端地址接入云端代理。",
        blocks: [
          {
            title: "claude_desktop_config.json (本地 Stdio 只读)",
            code: JSON.stringify(
              {
                mcpServers: {
                  "ats-delta": {
                    command: "python3",
                    args: [
                      "/path/to/ats-delta/ats_delta_mcp_server.py",
                    ],
                  },
                },
              },
              null,
              2
            ),
          },
          {
            title: "Remote MCP Streamable HTTP (Apify Standby / 自建)",
            code: JSON.stringify(
              {
                name: "ats-delta-mcp",
                transport: "streamable-http",
                url: "https://your-mcp-endpoint.example.com/mcp",
                tools: [
                  "search_ats_jobs",
                  "get_tech_stack_ranking",
                  "get_company_hiring_pulse",
                  "get_recent_delta_events",
                ],
                hardRowLimit: 25,
              },
              null,
              2
            ),
          },
        ],
      },
      apify: {
        note: "对应仓库 apify-actor/.actor/pay_per_event.json 真实定价，按实际交付事件收费（80% 开发者分润），无空跑月租。",
        blocks: [
          {
            title: "pay_per_event.json (真实 PPE 单价配置)",
            code: JSON.stringify(
              {
                "job-delta-event": {
                  eventTitle: "Structured ATS Delta Job Event",
                  eventPriceUsd: 0.0005,
                },
                "high-intent-signal": {
                  eventTitle: "High-Intent B2B Buying Trigger",
                  eventPriceUsd: 0.002,
                },
                "mcp-query-call": {
                  eventTitle: "Remote MCP Tool Query (max 50 items)",
                  eventPriceUsd: 0.005,
                },
              },
              null,
              2
            ),
          },
          {
            title: "Apify Actor API 调用示例 (带 $0.05 硬止损)",
            code: `curl -X POST "https://api.apify.com/v2/acts/<YOUR_ACTOR_ID>/runs?token=$APIFY_TOKEN&maxTotalChargeUsd=0.05" \\
  -H "Content-Type: application/json" \\
  -d '{
    "techStack": ["mcp", "claude"],
    "intentTags": ["ai_infra_buildout", "first_security_hire"],
    "minSalaryUsd": 200000,
    "maxItems": 25
  }'`,
          },
        ],
      },
      clay: {
        note: "直推 Clay HTTP API / Webhook 表作为实时采购意图信号源，每当企业新增合规官、AI 基建或技术栈切换即可自动触发个性化外联。",
        blocks: [
          {
            title: "Clay Webhook JSON Payload 模板",
            code: JSON.stringify(
              {
                event_type: "intent_trigger",
                ats: "greenhouse",
                company_slug: "replit",
                company_name: "Replit",
                role_title: "AI Agent Security Architect",
                intent_tags: ["compliance_push"],
                tech_signals: ["agent", "llm"],
                tech_stack_delta: ["fedramp"],
                salary_max_usd: 728000,
                is_remote: false,
                source_age_days: 6,
                job_url: "https://job-boards.greenhouse.io/replit/jobs/...",
                pii_email_stripped: true,
              },
              null,
              2
            ),
          },
          {
            title: "推送自测 cURL 命令",
            code: `curl -X POST "https://api.clay.com/v3/sources/webhook/<YOUR_HOOK_ID>" \\
  -H "Content-Type: application/json" \\
  -d '{"company_slug":"anthropic","intent_tags":["ai_infra_buildout"],"signal":"mcp"}'`,
          },
        ],
      },
    };

    const current = snippets[state.ammoTab];
    $("#ammo-body").innerHTML = `
      <p class="ammo-note">${esc(current.note)}</p>
      ${current.blocks
        .map(
          (b, idx) => `
          <div class="code-card">
            <div class="code-card-head">
              <span>${esc(b.title)}</span>
              <button type="button" class="copy-btn" data-copy-idx="${idx}">复制配置</button>
            </div>
            <pre class="code-pre"><code>${esc(b.code)}</code></pre>
          </div>
        `
        )
        .join("")}
    `;

    $("#ammo-body").querySelectorAll(".copy-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const text = current.blocks[Number(btn.dataset.copyIdx)].code;
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(text);
          } else {
            throw new Error("no clipboard");
          }
        } catch {
          const ta = document.createElement("textarea");
          ta.value = text;
          ta.style.position = "fixed";
          ta.style.opacity = "0";
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          ta.remove();
        }
        btn.textContent = "已复制";
        btn.classList.add("is-copied");
        showToast("已复制到剪贴板");
        setTimeout(() => {
          btn.textContent = "复制配置";
          btn.classList.remove("is-copied");
        }, 1600);
      });
    });
  }

  function openCompanyDrawer(companyId) {
    const c = state.companyIndex.get(companyId);
    if (!c) return;
    $("#company-drawer-title").textContent = c.name;
    $("#company-drawer-sub").textContent = `${ATS_LABELS[c.ats] || c.ats} · slug: ${c.slug} · 区域 ${c.region.toUpperCase()} · ${c.tier === "hot" ? "热档轮询" : "温档轮询"}`;

    const techEntries = Object.entries(c.tech_map || {}).sort((a, b) => b[1] - a[1]);
    const sampleRoles = (c.sample_role_ids || []).map((id) => state.roleIndex.get(id)).filter(Boolean);

    const techHtml = techEntries.length
      ? `<div class="tech-chips">${techEntries
          .map(
            ([tk, cnt]) =>
              `<button type="button" class="tech-chip" data-drawer-tech="${esc(tk)}">${esc(tk)} · ${cnt}</button>`
          )
          .join("")}</div>`
      : `<p class="ammo-note">该公司暂无匹配重点追踪栈。</p>`;

    const intentHtml = c.intents.length
      ? `<div class="cell-intent-list">${c.intents
          .map((it) => `<span class="text-intent">${esc(INTENT_LABELS[it] || it)} (${c.intent_map?.[it] || 0})</span>`)
          .join("")}</div>`
      : `<p class="ammo-note">当前无高亮 B2B 采购触发标签。</p>`;

    const deltaHtml = c.deltas.length
      ? `<div class="cell-intent-list">${c.deltas.map((dt) => `<span class="text-delta">+${esc(dt)}</span>`).join("")}</div>`
      : `<p class="ammo-note">较基线无新增技术栈标签。</p>`;

    const rolesHtml = sampleRoles.length
      ? sampleRoles
          .map(
            (r) => `
            <div class="drawer-role-item">
              <div>
                <div style="font-weight:600;color:var(--ink)">${esc(r.title)}</div>
                <div class="cell-sub">${esc(r.location || "-")} · ${fmtSalaryRange(r.min_usd, r.max_usd)}</div>
              </div>
              <a class="ext-link" href="${esc(r.url)}" target="_blank" rel="noopener noreferrer" aria-label="直投链接">↗</a>
            </div>
          `
          )
          .join("")
      : `<p class="ammo-note">本公司岗位未入选 Top 120 抽样，点击下方筛选按钮可联动检视更多同赛道企业。</p>`;

    $("#company-drawer-body").innerHTML = `
      <div class="kv-grid">
        <div class="kv-cell"><div class="kv-label">有效在招岗位</div><div class="kv-val">${fmtInt(c.jobs)}</div></div>
        <div class="kv-cell"><div class="kv-label">远程岗位占比</div><div class="kv-val">${c.remote_pct}%</div></div>
        <div class="kv-cell"><div class="kv-label">透明美元年薪最高</div><div class="kv-val">${c.max_usd ? fmtUsdK(c.max_usd) : "-"}</div></div>
        <div class="kv-cell"><div class="kv-label">B2B 采购意图岗</div><div class="kv-val">${fmtInt(c.intent_jobs)}</div></div>
      </div>
      <div>
        <h3 class="drawer-section-title">核心追踪技术栈 (点击筛选同栈企业)</h3>
        ${techHtml}
      </div>
      <div>
        <h3 class="drawer-section-title">B2B 采购意图信号</h3>
        ${intentHtml}
      </div>
      <div>
        <h3 class="drawer-section-title">较基线新增技术栈 (tech_stack_delta)</h3>
        ${deltaHtml}
      </div>
      <div>
        <h3 class="drawer-section-title">已抽样代表岗位</h3>
        ${rolesHtml}
      </div>
    `;

    $("#company-drawer-body").querySelectorAll("[data-drawer-tech]").forEach((btn) => {
      btn.addEventListener("click", () => {
        setTechFilter(btn.dataset.drawerTech);
        closeAllOverlays();
        $("#explorer").scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });

    $("#company-backdrop").hidden = false;
  }

  function closeAllOverlays() {
    $("#xcard-modal").hidden = true;
    $("#ammo-backdrop").hidden = true;
    $("#company-backdrop").hidden = true;
  }

  function setTechFilter(tk) {
    state.tech = state.tech === tk ? null : tk;
    renderShowdown();
    renderTop25();
    renderQuickTechChips();
    renderExplorer();
  }

  function setAtsFilter(ats) {
    state.ats = state.ats === ats ? "all" : ats;
    renderAtsBreakdown();
    renderExplorer();
  }

  function setIntentFilter(intent) {
    state.intent = state.intent === intent ? null : intent;
    renderIntentBreakdown();
    renderExplorer();
  }

  function resetAllFilters() {
    state.query = "";
    state.ats = "all";
    state.tech = null;
    state.intent = null;
    state.flags = { remote: false, highsal: false, intent: false, delta: false };
    state.showAllCompanies = false;
    $("#search-input").value = "";
    renderShowdown();
    renderTop25();
    renderAtsBreakdown();
    renderIntentBreakdown();
    renderQuickTechChips();
    renderExplorer();
  }

  function bindEvents() {
    // Theme switch
    document.querySelectorAll("#theme-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => applyTheme(btn.dataset.theme));
    });

    // Perspective switch
    document.querySelectorAll("#perspective-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => applyPerspective(btn.dataset.perspective));
    });

    // X 16:9 Card modal
    const openXCard = () => {
      state.xcardTheme = state.theme;
      renderXCard();
      $("#xcard-modal").hidden = false;
    };
    $("#open-xcard-btn").addEventListener("click", openXCard);
    $("#footer-xcard-btn").addEventListener("click", openXCard);
    $("#close-xcard-btn").addEventListener("click", () => ($("#xcard-modal").hidden = true));
    $("#xcard-modal").addEventListener("click", (e) => {
      if (e.target === $("#xcard-modal")) $("#xcard-modal").hidden = true;
    });
    document.querySelectorAll("#xcard-angle-tabs .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.xcardAngle = btn.dataset.angle;
        renderXCard();
      });
    });
    document.querySelectorAll("#xcard-theme-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.xcardTheme = btn.dataset.cardTheme;
        renderXCard();
      });
    });

    // Ammo drawer
    $("#open-ammo-btn").addEventListener("click", () => {
      renderAmmoDrawer();
      $("#ammo-backdrop").hidden = false;
    });
    $("#close-ammo-btn").addEventListener("click", () => ($("#ammo-backdrop").hidden = true));
    $("#ammo-backdrop").addEventListener("click", (e) => {
      if (e.target === $("#ammo-backdrop")) $("#ammo-backdrop").hidden = true;
    });
    document.querySelectorAll("#ammo-tabs .drawer-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.ammoTab = btn.dataset.ammo;
        renderAmmoDrawer();
      });
    });

    // Company drawer close
    $("#close-company-btn").addEventListener("click", () => ($("#company-backdrop").hidden = true));
    $("#company-backdrop").addEventListener("click", (e) => {
      if (e.target === $("#company-backdrop")) $("#company-backdrop").hidden = true;
    });

    // Tech category tabs
    document.querySelectorAll("#tech-cat-tabs .mini-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.techCat = btn.dataset.cat;
        document.querySelectorAll("#tech-cat-tabs .mini-tab").forEach((b) => b.classList.toggle("is-active", b === btn));
        renderTop25();
      });
    });

    // Explorer view tabs
    document.querySelectorAll("#view-tabs .view-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.view = btn.dataset.view;
        document.querySelectorAll("#view-tabs .view-tab").forEach((b) => {
          const on = b === btn;
          b.classList.toggle("is-active", on);
          b.setAttribute("aria-selected", String(on));
        });
        syncSortOptions();
        renderExplorer();
      });
    });

    // Search + controls
    $("#search-input").addEventListener("input", (e) => {
      state.query = e.target.value;
      renderExplorer();
    });
    $("#ats-select").addEventListener("change", (e) => {
      state.ats = e.target.value;
      renderAtsBreakdown();
      renderExplorer();
    });
    $("#sort-select").addEventListener("change", (e) => {
      state.sortBy = e.target.value;
      renderExplorer();
    });
    document.querySelectorAll("#quick-toggles .chip-toggle").forEach((btn) => {
      btn.addEventListener("click", () => {
        const f = btn.dataset.flag;
        state.flags[f] = !state.flags[f];
        renderExplorer();
      });
    });
    $("#reset-filters").addEventListener("click", resetAllFilters);

    // Delegated interactive filter clicks & company drawer opening
    document.addEventListener("click", (e) => {
      const techEl = e.target.closest("[data-set-tech]");
      if (techEl) {
        setTechFilter(techEl.dataset.setTech);
        return;
      }
      const atsEl = e.target.closest("[data-set-ats]");
      if (atsEl) {
        setAtsFilter(atsEl.dataset.setAts);
        return;
      }
      const intEl = e.target.closest("[data-set-intent]");
      if (intEl) {
        setIntentFilter(intEl.dataset.setIntent);
        return;
      }
      const coEl = e.target.closest("[data-company-id]");
      if (coEl && !e.target.closest("a")) {
        openCompanyDrawer(coEl.dataset.companyId);
      }
    });

    // Keyboard shortcuts: '/' focuses search, Escape closes overlays
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeAllOverlays();
      } else if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
        e.preventDefault();
        $("#search-input").focus();
      }
    });
  }

  async function init() {
    applyTheme(state.theme);
    bindEvents();
    const res = await fetch("data.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status} loading data.json`);
    state.data = await res.json();
    state.data.companies.forEach((c) => state.companyIndex.set(c.id, c));
    state.data.roles.forEach((r) => state.roleIndex.set(r.id, r));

    applyPerspective(state.perspective);
    syncSortOptions();
    renderSummary();
    renderShowdown();
    renderTop25();
    renderSalaryHistogram();
    renderAtsBreakdown();
    renderIntentBreakdown();
    renderQuickTechChips();
    renderExplorer();
  }

  init().catch((err) => {
    console.error("Terminal init failed:", err);
    const el = document.querySelector("#main-subtitle");
    if (el) el.textContent = `数据加载失败: ${err.message}`;
  });
})();
