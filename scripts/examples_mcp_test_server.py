"""用于联调验证的极简 MCP stdio server（JSON-RPC 2.0 换行协议）。"""
import json
import sys

TOOLS = [{
    "name": "echo",
    "description": "回显输入的文本（测试用）",
    "inputSchema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
}]

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except json.JSONDecodeError:
        continue
    method = req.get("method")
    rid = req.get("id")
    if method == "initialize":
        result = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "test-server", "version": "0.1"},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        args = (req.get("params") or {}).get("arguments") or {}
        result = {"content": [{"type": "text", "text": "ECHO: " + str(args.get("text", ""))}], "isError": False}
    else:
        result = {}
    resp = {"jsonrpc": "2.0", "id": rid, "result": result}
    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
    sys.stdout.flush()
