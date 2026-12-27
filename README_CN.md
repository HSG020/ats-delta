# ATS/DELTA · 零代理全球直投招聘与技术栈实时情报终端

[![License: MIT](https://img.shields.io/badge/License-MIT-orange.svg)](LICENSE)
[![Python 3.10+ 零第三方依赖](https://img.shields.io/badge/Python-3.10%2B%20零依赖-blue.svg)](#30-秒快速上手)
[![代理成本: $0](https://img.shields.io/badge/代理成本-%240-brightgreen.svg)](#合规与数据源署名)

> **直连 Greenhouse、SmartRecruiters、Lever 与 Ashby 四大官方公开 JSON 端点：实采 1,358 家在招企业、168,753 条有效岗位、32,722 条透明美元折算年薪——`$0` 住宅代理、0 登录 Cookie、0 邮箱 PII 泄露。**

[**在线交互体验 (Live Demo)**](https://ats-delta-terminal.kanyewestbow.workers.dev) · [**English README**](README.md) · [**30 秒上手**](#30-秒快速上手) · [**联系与定制合作**](#联系我与定制合作)

![ATS/DELTA 终端预览](assets/preview-dark.png)

---

## 为什么开源它？

市面上很多招聘情报与 B2B 线索工具动辄每月收几百美金，本质只是爬公开招聘页再二次包装。
这套 **ATS/DELTA** 完全使用 **Python 标准库（无需 `pip install` 任何第三方包）** 实现，零代理成本即可跑通全球科技公司职位采集、多币种汇率年薪折算、6 维变化追踪（Delta）与黑曜石/宣纸双主题交互终端。

对于大家平时觉得麻烦、重复、又不想花冤枉钱的小基础设施，我选择**全部干净开源**；把精力留给更硬核、更有价值的企业定制与复杂系统交付。如果它帮到了你，欢迎点个 Star！

---

## 内置实采快照核心发现（1,358 家企业 · 168,753 条在招岗位）

仓库 `terminal/dist/data.json` 自带一份零代理全量快照，打开浏览器即可交互筛选：

- **Claude vs OpenAI（雇主覆盖面）**：**363 家 vs 145 家（`2.50×`）**——249 家公司只提 Claude，114 家同时招，仅 31 家只提 OpenAI。
- **MCP 协议 vs Rust 语言**：**218 家 vs 196 家（`+22 家反超`）**——MCP 相关岗位中位美元年薪达 **`$214,850`**。
- **Agent 系统 vs LLM 基础岗**：**529 家 vs 398 家（`+131 家`）**——39.0% 的企业在招 Agent 相关岗位（中位年薪 **`$214,550`**）。
- **透明美元折算年薪**：共 **32,722 条**（P25 `$98.5K` · 中位 P50 **`$157.5K`** · P75 `$210K` · P90 `$265K`，上限 `≥$200K` 达 13,920 条）。
- **B2B 采购触发意图**：识别 **3,859 条意图岗位 / 504 家买家**（合规审计推进 342 家、AI 基建扩建 304 家、首位安全官 112 家、数据架构迁移 5 家）。

---

## 30 秒快速上手

仅需 **Python 3.10+**，无需安装依赖、无需 API Key、无需代理。

### 1. 直接打开内置交互终端

```bash
git clone https://github.com/HSG020/ats-delta.git
cd ats-delta
python3 -m http.server 8080 --directory terminal/dist
```

浏览器访问 `http://localhost:8080` 即可体验：支持 **黑曜石 / 宣纸** 双主题、**极客情报 / 老板示范** 视角切换、全文搜索、技术栈渗透热力矩阵与 **16:9 分享图卡** 导出。

### 2. 零成本采集你自己的实时数据

```bash
# 快速试跑：直采内置 83 家高信号科技大厂（约 15~30 秒）
python3 ats_delta_engine.py

# 扩量发现：从公开目录聚合 4,000+ 官方 ATS 企业列表
python3 discover_slugs.py

# 礼貌分层增量采集 + 导出 JSONL
python3 ats_delta_engine.py --from-db --max-companies 300 --export-jsonl exports/active_jobs.jsonl

# 用你最新采集的 SQLite 重建静态交互看板
python3 terminal/build_terminal.py
```

### 3. 接入本地 MCP（Claude Desktop / Cursor / Codex / Antigravity）

```json
{
  "mcpServers": {
    "ats-delta": {
      "command": "python3",
      "args": ["/你的绝对路径/ats-delta/ats_delta_mcp_server.py"],
      "env": {
        "ATS_DELTA_DB": "/你的绝对路径/ats-delta/ats_delta.sqlite3"
      }
    }
  }
}
```

---

## 合规与数据源署名

- **零代理 / 零 Cookie / 零绕过**：全程尊重 `ETag` / `304` 增量缓存、`429 Retry-After` 退避与 `403` 立即跳过；
- **零个人隐私存储**：自动剥离邮箱与电话，`build_terminal.py` 内置 0 邮箱 PII 强断言；
- **不存储版权正文**：仅存结构化事实、提取信号、折算薪资与官方直投链接；
- **公开名册署名**：企业候选列表综合自 [YC-OSS](https://github.com/yc-oss/api)、[SimplifyJobs](https://github.com/SimplifyJobs) 与 [storesignalhq/ats-job-boards](https://github.com/storesignalhq/ats-job-boards)（CC BY 4.0）。

---

<!-- CONTACT_CN:START -->
## 联系我与定制合作

日常顺手、通用、能帮到大家的小工具我会持续免费开源；如果你有更复杂、高价值的商业项目需要落地，欢迎直接找我聊：

- **专注方向**：企业 AI 工作流与多智能体落地 · 数据清洗与决策驾驶舱定制 · 商业产品演示片与 3D/WebAR 视觉交付
- **微信直连（WeChat）**：`DMTGAI20`（加好友备注来意或「开源」）
- **Telegram**：[@kanyebow](https://t.me/kanyebow)
- **WhatsApp**：`@kanyebow`
- **X / Twitter**：[@shbow77](https://x.com/shbow77)
- **商务合作邮箱**：[kanye@studio.kanyebow.com](mailto:kanye@studio.kanyebow.com)
- **个人官网 & 390 个在线体验站**：[kanyebow.com](https://kanyebow.com) · [travisbow.com](https://travisbow.com) · [demo.kanyebow.com](https://demo.kanyebow.com)
- **AI 技能商店与全量对比目录**：[Agensi 16 套技能（含 3 免费）与 4 套组合包](https://www.agensi.io/r/KANYEBOW?to=/creators/kanye-bow&utm_source=github_cn) · [技能对比页](https://stack.travisbow.com/skills/)
- **作品与案例展厅**：[stack.travisbow.com/cases](https://stack.travisbow.com/cases)
- **中文自媒体入口**：微信公众号「**破维新境**」（回复 `开发` / `合作` / `学习` / `清单`）｜视频号「**黑士怪**」｜小红书「**小黑挖金机**」
<!-- CONTACT_CN:END -->
---

## 开源协议

基于 [MIT License](LICENSE) 开源，欢迎免费使用、二次开发和转发分享。
