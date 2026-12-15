"""A48 (N26): a locked instance answers every MCP request with HTTP 200 JSON-RPC (PRD 3.5); web stays 503."""
import http.server
import json
import threading

import httpx

from test_acceptance import InjectProxy, assert_locked, bridge_call, mcp_result


def test_a48_locked_replies(unlocked):
    inst, url = unlocked, unlocked.cfg["public_url"]
    text, tools = f"memo0 is locked - unlock here: {url}", mcp_result(unlocked, "tools/list")["tools"]
    InjectProxy.token = inst.new_token("a48", ["wiki:r"])
    inst.lock()
    try:
        for path in ("/mcp", f"/{inst.cfg['name']}/mcp"):
            post = lambda body: httpx.post(inst.mcp_url.removesuffix("/mcp") + path, timeout=60, headers={  # noqa: E731
                "content-type": "application/json", "accept": "application/json, text/event-stream"},
                content=body if isinstance(body, str) else json.dumps(body))
            rpc = lambda method, params=None, **i: post({"jsonrpc": "2.0", "method": method, "params": params or {}, **i})  # noqa: E731
            r = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "a48", "version": "1"}}, id=1)
            assert r.status_code == 200 and r.headers["content-type"].startswith("application/json"), (path, r.status_code, r.text)
            res = r.json()["result"]
            assert res["protocolVersion"] == "2025-06-18" and "tools" in res["capabilities"] and res["serverInfo"]["name"], res
            assert res["instructions"] == text, res
            assert rpc("notifications/initialized").status_code == 202
            r = rpc("tools/list", id=2)
            assert r.status_code == 200 and r.json()["result"]["tools"] == tools, r.text
            assert_locked(inst, rpc("tools/call", {"name": "fact_recall", "arguments": {"query": "a48"}}, id=3))
            for r, code in ((rpc("ping", id=4), -32000), (post("{not json"), -32700)):
                assert r.status_code == 200, (code, r.status_code, r.text)
                e = r.json()["error"]
                assert e["code"] == code and text in e["message"], e
            assert rpc("ping", id=5).json()["error"]["data"] == {"error": "locked", "unlock_url": url}
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 13119), InjectProxy)  # the bridge path of A14
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            locked = json.dumps(bridge_call(inst, 13119, "wiki_list"))
            assert "locked" in locked and url in locked, locked
        finally:
            srv.shutdown()
            srv.server_close()
        r = inst.web.get("/docs", auth=inst.auth())
        assert r.status_code == 503 and "Locked." in r.text
    finally:
        inst.unlock()
        inst.wait_ready()
