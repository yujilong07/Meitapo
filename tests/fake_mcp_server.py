"""A small MCP server over stdio for tests: a real process speaking the protocol.

Tools: echo (returns its text), fail (isError), slow (sleeps `seconds`), crash (exits),
env (returns the variable `name`), shaped (a schema with $ref and oneOf), and with
`--many N` that many more, listed two to a page. `--noise` prints a line that is not
JSON-RPC first and asks the client for a ping; `--hang` never answers initialize;
`--mute` closes its stdout after initialize but goes on running a while; `--stubborn`
starts a child (tool `child` gives its pid) and goes on after its stdin ends.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

args = sys.argv[1:]
many = int(args[args.index("--many") + 1]) if "--many" in args else 0
TOOLS = [
    {"name": "echo", "description": "Say the text back.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "fail", "description": "Always fails.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "slow", "description": "Sleeps.", "inputSchema": {"type": "object", "properties": {"seconds": {"type": "number"}}}},
    {"name": "crash", "description": "Exits.", "inputSchema": {"type": "object"}},
    {"name": "env", "description": "A variable.", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}}},
    {"name": "child", "description": "The pid of a child it started.", "inputSchema": {"type": "object"}},
    {
        "name": "shaped.tool",
        "description": "A schema with parts a grammar cannot hold.",
        "inputSchema": {
            "type": "object",
            "$defs": {"Item": {"type": "object", "properties": {"id": {"type": "integer"}}}},
            "properties": {
                "item": {"$ref": "#/$defs/Item"},
                "mode": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
                "tags": {"type": "array", "items": {"type": "string", "pattern": "^[a-z]+$"}},
                "kind": {"type": ["string", "null"], "enum": ["a", "b"]},
            },
            "required": ["item", "missing"],
            "additionalProperties": False,
        },
    },
] + [{"name": f"extra{n}", "description": f"Extra {n}.", "inputSchema": {"type": "object"}} for n in range(many)]


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def result(number: int, value: dict) -> None:
    send({"jsonrpc": "2.0", "id": number, "result": value})


def text(value: str, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": value}], "isError": error}


child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) if "--stubborn" in args else None
sys.stderr.write("fake server starting\n")
sys.stderr.flush()
if "--noise" in args:
    sys.stdout.write("hello, not json\n")
    sys.stdout.flush()
for line in sys.stdin:
    message = json.loads(line)
    method, number, params = message.get("method"), message.get("id"), message.get("params") or {}
    if method is None:
        continue  # an answer to our ping, or a notification
    if method == "initialize":
        if "--hang" in args:
            continue
        if "--noise" in args:
            send({"jsonrpc": "2.0", "id": "p1", "method": "ping"})
        result(number, {"protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}})
        if "--mute" in args:
            sys.stdout.close()
            os.close(1)
            time.sleep(20)
            sys.exit(0)
    elif method == "tools/list":
        start = int(params.get("cursor") or 0)
        page = TOOLS[start : start + 2]
        more = {"nextCursor": str(start + 2)} if start + 2 < len(TOOLS) else {}
        result(number, {"tools": page, **more})
    elif method == "tools/call":
        name, arguments = params.get("name"), params.get("arguments") or {}
        if name == "echo":
            result(number, text(f"echo: {arguments.get('text', '')}"))
        elif name == "fail":
            result(number, text("it failed", error=True))
        elif name == "slow":
            time.sleep(float(arguments.get("seconds", 5)))
            result(number, text("slept"))
        elif name == "crash":
            sys.exit(3)
        elif name == "env":
            result(number, text(os.environ.get(str(arguments.get("name")), "(unset)")))
        elif name == "child":
            result(number, text(str(child.pid if child else 0)))
        else:
            send({"jsonrpc": "2.0", "id": number, "error": {"code": -32602, "message": f"no tool {name}"}})
    elif number is not None:
        send({"jsonrpc": "2.0", "id": number, "error": {"code": -32601, "message": "no such method"}})
if "--stubborn" in args:
    time.sleep(60)  # stdin ended, and it does not care
