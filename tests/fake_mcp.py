"""A tiny stdio MCP server used by the tests."""
import json
import sys


def reply(i, result):
    print(json.dumps({"jsonrpc": "2.0", "id": i, "result": result}), flush=True)


for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "initialize":
        # also send the client a request it doesn't support, which it must answer with an error
        print(json.dumps({"jsonrpc": "2.0", "id": "srv-1", "method": "roots/list"}), flush=True)
        reply(m["id"], {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fake", "version": "1"}})
    elif m.get("method") == "tools/list":
        if not m.get("params", {}).get("cursor"):
            reply(m["id"], {"tools": [{"name": "add", "description": "Add two integers",
                                       "inputSchema": {"type": "object"}}], "nextCursor": "p2"})
        else:
            reply(m["id"], {"tools": [{"name": "fail", "description": "Always fails"}]})
    elif m.get("method") == "tools/call":
        p = m["params"]
        if p["name"] == "add":
            reply(m["id"], {"content": [{"type": "text", "text": str(p["arguments"]["a"] + p["arguments"]["b"])}]})
        else:
            reply(m["id"], {"content": [{"type": "text", "text": "nope"}], "isError": True})
