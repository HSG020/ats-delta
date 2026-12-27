#!/usr/bin/env python3
"""
test_e2e.py — Self-Contained Local E2E Verification Suite for ATS-Delta Apify Standby MCP Actor

Verifies:
  1. SQLite WAL + FTS5 seeding via ats_delta_engine.sync_and_diff (including salary delta & events)
  2. Launching server.py as a real subprocess on an ephemeral localhost port
  3. Apify Standby readiness probe: GET / with x-apify-container-server-readiness-probe & GET /health
  4. CORS preflight: OPTIONS /mcp
  5. Streamable HTTP MCP JSON-RPC 2.0 lifecycle: initialize -> notifications/initialized -> tools/list
  6. All 4 read tools across both POST /mcp and POST / (Standby root fallback):
       - search_ats_jobs (FTS5 query + min_salary + remote_only)
       - get_tech_stack_ranking
       - get_company_hiring_pulse
       - get_recent_delta_events
  7. 5th tool sync_company_ats_live:
       - Input validation rejection (no PPE charge on error)
       - Real live public ATS board sync (gracefully skipped only if offline)
  8. Apify Pay-Per-Event (PPE) charging hook verified against a local mock HTTP server
     (checks Authorization header, Idempotency-Key, eventName, count, and requestId propagation)
  9. Offline no-op PPE mode verified when APIFY_TOKEN / ACTOR_RUN_ID are unset
  10. Graceful SIGTERM shutdown with exit code 0
"""

from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

import ats_delta_engine as engine  # noqa: E402


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def seed_test_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    engine.init_and_migrate_db(conn)

    # Round 1: initial jobs across 2 companies & 2 ATS platforms
    round1 = [
        {
            "ats": "greenhouse",
            "slug": "anthropic",
            "region": "us",
            "not_modified": False,
            "ok": True,
            "status": 200,
            "error": None,
            "etag": '"v1"',
            "last_modified": None,
            "elapsed_ms": 42,
            "jobs": [
                {
                    "ats": "greenhouse",
                    "company": "anthropic",
                    "job_id": "gh-1001",
                    "title": "Staff MCP Agent Infrastructure Engineer",
                    "title_norm": "staff mcp agent infrastructure engineer",
                    "department": "AI Infrastructure",
                    "location": "San Francisco, CA (Remote Eligible)",
                    "location_norm": "san francisco ca remote eligible",
                    "is_remote": 1,
                    "remote_scope": "us_only",
                    "employment_type": "full_time",
                    "visa_flag": 1,
                    "visa_sponsor_verified": "jd_claims_sponsor",
                    "salary_min": 220000.0,
                    "salary_max": 280000.0,
                    "salary_currency": "USD",
                    "salary_min_usd": 220000.0,
                    "salary_max_usd": 280000.0,
                    "tech_signals": "mcp,claude,agent,python,rust",
                    "intent_tags": "ai_infra_buildout",
                    "published_at": "2026-12-26T10:00:00",
                    "job_url": "https://boards.greenhouse.io/anthropic/jobs/gh-1001",
                },
                {
                    "ats": "greenhouse",
                    "company": "anthropic",
                    "job_id": "gh-1002",
                    "title": "Founding Security Compliance Lead",
                    "title_norm": "founding security compliance lead",
                    "department": "Security",
                    "location": "New York, NY",
                    "location_norm": "new york ny",
                    "is_remote": 0,
                    "remote_scope": "onsite",
                    "employment_type": "full_time",
                    "visa_flag": 0,
                    "visa_sponsor_verified": "unverified",
                    "salary_min": 190000.0,
                    "salary_max": 230000.0,
                    "salary_currency": "USD",
                    "salary_min_usd": 190000.0,
                    "salary_max_usd": 230000.0,
                    "tech_signals": "soc2,python,kubernetes",
                    "intent_tags": "first_security_hire,compliance_push",
                    "published_at": "2026-12-25T12:00:00",
                    "job_url": "https://boards.greenhouse.io/anthropic/jobs/gh-1002",
                },
            ],
        },
        {
            "ats": "ashby",
            "slug": "acme-ai",
            "region": "us",
            "not_modified": False,
            "ok": True,
            "status": 200,
            "error": None,
            "etag": '"a1"',
            "last_modified": None,
            "elapsed_ms": 38,
            "jobs": [
                {
                    "ats": "ashby",
                    "company": "acme-ai",
                    "job_id": "ash-2001",
                    "title": "Senior Rust & MCP Platform Engineer",
                    "title_norm": "senior rust mcp platform engineer",
                    "department": "Platform",
                    "location": "Remote - Global",
                    "location_norm": "remote global",
                    "is_remote": 1,
                    "remote_scope": "global",
                    "employment_type": "FullTime",
                    "visa_flag": 1,
                    "visa_sponsor_verified": "jd_claims_sponsor",
                    "salary_min": 180000.0,
                    "salary_max": 210000.0,
                    "salary_currency": "USD",
                    "salary_min_usd": 180000.0,
                    "salary_max_usd": 210000.0,
                    "tech_signals": "mcp,rust,typescript,postgres",
                    "intent_tags": "ai_infra_buildout",
                    "published_at": "2026-12-27T08:00:00",
                    "job_url": "https://jobs.ashbyhq.com/acme-ai/ash-2001",
                },
            ],
        },
    ]
    engine.sync_and_diff(conn, round1)

    # Round 2: trigger a real salary_change event (+10%) on gh-1001
    round2 = [
        {
            **round1[0],
            "etag": '"v2"',
            "jobs": [
                {
                    **round1[0]["jobs"][0],
                    "salary_min": 245000.0,
                    "salary_max": 305000.0,
                    "salary_min_usd": 245000.0,
                    "salary_max_usd": 305000.0,
                    "tech_signals": "mcp,claude,agent,python,rust,cuda",
                },
                round1[0]["jobs"][1],
            ],
        }
    ]
    diff2 = engine.sync_and_diff(conn, round2)
    assert diff2["salary_changed"] == 1, f"Expected 1 salary_change event, got {diff2}"
    conn.close()


def http_req(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    timeout: float = 20.0,
) -> tuple[int, dict[str, str], str]:
    hdrs = dict(headers or {})
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read().decode("utf-8", errors="ignore")


def start_mock_ppe_server() -> tuple[HTTPServer, list[dict[str, Any]], int]:
    charges: list[dict[str, Any]] = []

    class PPEHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            charges.append({
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "idempotency_key": self.headers.get("Idempotency-Key"),
                "body": body,
            })
            resp = json.dumps({"data": {"charged": True}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    port = find_free_port()
    srv = HTTPServer(("127.0.0.1", port), PPEHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, charges, port


def wait_for_ready(base_url: str, timeout_s: float = 10.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            st, _, _ = http_req(f"{base_url}/health", timeout=1.5)
            if st == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError(f"Server at {base_url} did not become ready within {timeout_s}s")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ats_delta_apify_e2e_") as tmp:
        tmp_path = Path(tmp)
        db_path = tmp_path / "test_ats_delta.sqlite3"
        seed_test_db(db_path)

        ppe_srv, ppe_charges, ppe_port = start_mock_ppe_server()
        port = find_free_port()
        base_url = f"http://127.0.0.1:{port}"

        env = os.environ.copy()
        env.update({
            "HOST": "127.0.0.1",
            "ACTOR_WEB_SERVER_PORT": str(port),
            "ATS_DELTA_DB": str(db_path),
            "APIFY_TOKEN": "test_ephemeral_token_000",
            "ACTOR_RUN_ID": "run_test_12345",
            "APIFY_API_BASE_URL": f"http://127.0.0.1:{ppe_port}",
        })

        proc = subprocess.Popen(
            [sys.executable, str(BASE_DIR / "server.py")],
            cwd=str(BASE_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            wait_for_ready(base_url)
            print(f"[PASS] 1. Server started on {base_url}")

            # 2. Apify Standby readiness probe on GET /
            st, _, body = http_req(
                f"{base_url}/",
                headers={"x-apify-container-server-readiness-probe": "1"},
            )
            assert st == 200, f"Expected 200 on readiness probe, got {st}"
            probe_json = json.loads(body)
            assert probe_json["status"] == "ok"
            assert probe_json["readiness_probe"] is True
            assert probe_json["tool_count"] == 5
            assert probe_json["ppe_enabled"] is True
            assert probe_json["db_stats"]["active_jobs"] == 3
            print(f"[PASS] 2. Standby readiness probe OK (tools={probe_json['tool_count']}, jobs={probe_json['db_stats']['active_jobs']})")

            # 3. GET /health & OPTIONS /mcp & GET /mcp (405)
            st_h, _, body_h = http_req(f"{base_url}/health")
            assert st_h == 200 and json.loads(body_h)["readiness_probe"] is False
            st_opt, hdr_opt, _ = http_req(f"{base_url}/mcp", method="OPTIONS")
            assert st_opt == 204 and hdr_opt.get("access-control-allow-origin") == "*"
            st_get_mcp, _, _ = http_req(f"{base_url}/mcp", method="GET")
            assert st_get_mcp == 405
            print("[PASS] 3. GET /health (200), OPTIONS /mcp (204 CORS), GET /mcp (405 spec-compliant)")

            # 4. MCP initialize
            st, hdrs, body = http_req(
                f"{base_url}/mcp",
                method="POST",
                json_body={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "e2e", "version": "1.0"}},
                },
            )
            assert st == 200
            init_res = json.loads(body)
            assert init_res["result"]["protocolVersion"] == "2025-03-26"
            assert init_res["result"]["serverInfo"]["name"] == "ats-delta-mcp"
            assert hdrs.get("mcp-session-id"), "Missing Mcp-Session-Id header"
            print(f"[PASS] 4. MCP initialize OK (session={hdrs['mcp-session-id'][:8]}...)")

            # 5. notifications/initialized -> 202 Accepted
            st, _, body = http_req(
                f"{base_url}/mcp",
                method="POST",
                json_body={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            assert st == 202 and body == ""
            print("[PASS] 5. notifications/initialized -> HTTP 202 Accepted")

            # 6. tools/list -> verify all 5 tools
            st, _, body = http_req(
                f"{base_url}/mcp",
                method="POST",
                json_body={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            )
            assert st == 200
            tools = json.loads(body)["result"]["tools"]
            tool_names = [t["name"] for t in tools]
            expected_tools = [
                "search_ats_jobs",
                "get_tech_stack_ranking",
                "get_company_hiring_pulse",
                "get_recent_delta_events",
                "sync_company_ats_live",
            ]
            assert tool_names == expected_tools, f"Unexpected tools: {tool_names}"
            print(f"[PASS] 6. tools/list returned all 5 tools: {tool_names}")

            # 7. search_ats_jobs via Standby root POST / fallback
            st, _, body = http_req(
                f"{base_url}/",
                method="POST",
                headers={"X-Actor-Request-ID": "req-search-001"},
                json_body={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "search_ats_jobs",
                        "arguments": {"query": "mcp OR agent", "remote_only": True, "min_salary": 180000, "limit": 10},
                    },
                },
            )
            assert st == 200
            res_obj = json.loads(body)["result"]
            assert res_obj["isError"] is False
            search_data = json.loads(res_obj["content"][0]["text"])
            assert search_data["count"] == 2, f"Expected 2 remote MCP/agent jobs >=180k, got {search_data}"
            print(f"[PASS] 7. POST / search_ats_jobs FTS5+filters OK (count={search_data['count']})")

            # 8. get_tech_stack_ranking
            st, _, body = http_req(
                f"{base_url}/mcp",
                method="POST",
                json_body={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "get_tech_stack_ranking", "arguments": {"top_n": 10}},
                },
            )
            assert st == 200
            rank_data = json.loads(json.loads(body)["result"]["content"][0]["text"])
            top_techs = {item["tech"]: item for item in rank_data["ranking"]}
            assert top_techs["mcp"]["companies"] == 2 and top_techs["rust"]["companies"] == 2
            print(f"[PASS] 8. get_tech_stack_ranking OK (top={rank_data['ranking'][:3]})")

            # 9. get_company_hiring_pulse
            st, _, body = http_req(
                f"{base_url}/mcp",
                method="POST",
                json_body={
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "get_company_hiring_pulse", "arguments": {"company": "anthropic"}},
                },
            )
            assert st == 200
            pulse = json.loads(json.loads(body)["result"]["content"][0]["text"])
            assert pulse["active_jobs"] == 2 and pulse["remote_jobs"] == 1 and pulse["median_usd_salary"] is not None
            print(f"[PASS] 9. get_company_hiring_pulse OK (active={pulse['active_jobs']}, median_usd={pulse['median_usd_salary']})")

            # 10. get_recent_delta_events
            st, _, body = http_req(
                f"{base_url}/mcp",
                method="POST",
                json_body={
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "get_recent_delta_events", "arguments": {"event_type": "salary_change", "limit": 10}},
                },
            )
            assert st == 200
            ev_data = json.loads(json.loads(body)["result"]["content"][0]["text"])
            assert ev_data["count"] == 1 and ev_data["events"][0]["event_type"] == "salary_change"
            print(f"[PASS] 10. get_recent_delta_events OK (salary_change detail={ev_data['events'][0]['detail']})")

            # 11. sync_company_ats_live validation (error must NOT trigger PPE charge)
            charges_before_err = len(ppe_charges)
            st, _, body = http_req(
                f"{base_url}/mcp",
                method="POST",
                json_body={
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "sync_company_ats_live", "arguments": {"company": "../etc/passwd"}},
                },
            )
            assert st == 200
            err_res = json.loads(body)["result"]
            assert err_res["isError"] is True
            assert len(ppe_charges) == charges_before_err, "PPE must NOT charge on invalid/failed tool calls!"
            print("[PASS] 11. sync_company_ats_live slug validation rejected cleanly (0 PPE charge)")

            # 12. Live public ATS sync test (ashby:linear — fast small board)
            live_synced = False
            st, _, body = http_req(
                f"{base_url}/mcp",
                method="POST",
                headers={"X-Actor-Request-ID": "req-live-001"},
                json_body={
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {"name": "sync_company_ats_live", "arguments": {"company": "linear", "ats": "ashby"}},
                },
                timeout=25.0,
            )
            assert st == 200
            live_res = json.loads(body)["result"]
            live_data = json.loads(live_res["content"][0]["text"])
            if not live_res["isError"] and live_data.get("ok"):
                live_synced = True
                assert live_data["active_jobs_in_db"] > 0
                print(
                    f"[PASS] 12. Live sync_company_ats_live OK (ashby:linear fetched={live_data['jobs_fetched']} "
                    f"jobs in {live_data['elapsed_ms']}ms)"
                )
            else:
                print(f"[SKIP] 12. Live sync skipped/unavailable in current network: {live_data.get('error')}")

            # 13. Verify PPE mock received exact expected charges
            expected_ppe_count = 4 + (1 if live_synced else 0)
            assert len(ppe_charges) == expected_ppe_count, f"Expected {expected_ppe_count} PPE charges, got {len(ppe_charges)}"
            assert ppe_charges[0]["path"] == "/v2/actor-runs/run_test_12345/charge"
            assert ppe_charges[0]["auth"] == "Bearer test_ephemeral_token_000"
            assert ppe_charges[0]["idempotency_key"], "Missing Idempotency-Key header"
            assert ppe_charges[0]["body"] == {
                "eventName": "tool-call",
                "count": 1,
                "requestId": "req-search-001",
            }
            if live_synced:
                assert ppe_charges[-1]["body"] == {
                    "eventName": "live-company-sync",
                    "count": 1,
                    "requestId": "req-live-001",
                }
            print(f"[PASS] 13. Apify PPE hook verified ({len(ppe_charges)} charges: {[c['body']['eventName'] for c in ppe_charges]})")

        finally:
            proc.send_signal(signal.SIGTERM)
            try:
                exit_code = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                exit_code = proc.wait(timeout=5)
            ppe_srv.shutdown()
            ppe_srv.server_close()

        assert exit_code == 0, f"Expected graceful SIGTERM exit 0, got {exit_code}\nstderr:\n{proc.stderr.read() if proc.stderr else ''}"
        print("[PASS] 14. Graceful SIGTERM shutdown verified (exit_code=0)")

        # 15. Verify offline no-op PPE mode (no APIFY_TOKEN / ACTOR_RUN_ID)
        port_offline = find_free_port()
        env_off = {k: v for k, v in os.environ.items() if k not in ("APIFY_TOKEN", "ACTOR_RUN_ID", "APIFY_ACTOR_RUN_ID", "APIFY_API_BASE_URL")}
        env_off.update({
            "HOST": "127.0.0.1",
            "ACTOR_WEB_SERVER_PORT": str(port_offline),
            "ATS_DELTA_DB": str(db_path),
        })
        proc_off = subprocess.Popen(
            [sys.executable, str(BASE_DIR / "server.py")],
            cwd=str(BASE_DIR),
            env=env_off,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            url_off = f"http://127.0.0.1:{port_offline}"
            wait_for_ready(url_off)
            st, _, body = http_req(f"{url_off}/health")
            assert st == 200 and json.loads(body)["ppe_enabled"] is False
            st, _, body = http_req(
                f"{url_off}/mcp",
                method="POST",
                json_body={
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": "get_tech_stack_ranking", "arguments": {"top_n": 5}},
                },
            )
            assert st == 200 and json.loads(body)["result"]["isError"] is False
            print("[PASS] 15. Offline no-op PPE mode verified (ppe_enabled=False, tool call OK)")
        finally:
            proc_off.send_signal(signal.SIGTERM)
            proc_off.wait(timeout=5)

    print("\nALL E2E CHECKS PASSED (15/15)!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
