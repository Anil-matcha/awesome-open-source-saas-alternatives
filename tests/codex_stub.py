"""A stand-in for the Codex CLI, for tests only. No model, no network.

Speaks the parts of the CLI OpenSkydive uses: `features list`, `login status`,
`mcp list --json`, and `app-server` (JSON-RPC over stdio, one JSON object per
line). It refuses to run unless OpenSkydive's lockdown is on the wire: shell
disabled on the command line, MCP servers disabled, and every thread
read-only, never-approve, ephemeral, with exactly one dynamic tool.

Environment:
  CODEX_STUB_LOG    JSONL file: argv and every message received
  CODEX_STUB_LINES  JSON list of turns, each a list of command lines (the last repeats)
  CODEX_STUB_MODE   lines (default) | text | shell | hang | signed-out | api-key | no-shell-feature |
                    mcp-list-fails | mcp-list-garbage | mcp-still-on | mcp-status-unsupported
"""

import json
import os
import sys

MODE = os.environ.get("CODEX_STUB_MODE", "lines")
LOG = os.environ.get("CODEX_STUB_LOG")
TURNS = json.loads(os.environ.get("CODEX_STUB_LINES") or "null") or [["press cmd+t", 'done "opened a new Safari tab"']]
FEATURES = [
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "web_search_request",
    "view_image",
    "multi_agent",
    "image_generation",
    "fast_mode",
]


def log(entry):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")


def out(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    msg = json.loads(line)
    log({"in": msg})
    return msg


def servers(disabled):
    """What the user's config holds; one server comes from a plugin, like real Codex."""
    out = [
        {"name": "demo-server", "enabled": True, "transport": {"type": "stdio"}},
        {"name": "already-off", "enabled": False},
    ]
    if "plugins" not in disabled:
        out.append({"name": "plugin-server", "enabled": True, "transport": {"type": "stdio"}})
    return out


def split_flags(args):
    """Leading --disable/-c pairs (Codex takes them before the subcommand too)."""
    disabled = []
    while len(args) >= 2 and args[0] in ("--disable", "-c"):
        if args[0] == "--disable":
            disabled.append(args[1])
        args = args[2:]
    return disabled, args


def cli():
    args = sys.argv[1:]
    log({"argv": args, "cwd": os.getcwd(), "env": sorted(os.environ), "path": os.environ.get("PATH", "")})
    top_disabled, args = split_flags(args)
    if args[:2] == ["features", "list"]:
        for f in FEATURES:
            if MODE == "no-shell-feature" and f == "shell_tool":
                continue
            print(f"{f:<40} stable             true")
        return 0
    if args[:2] == ["login", "status"]:
        if MODE == "signed-out":
            print("Not logged in", file=sys.stderr)
            return 1
        print("Logged in using an API key - sk-stub***1234" if MODE == "api-key" else "Logged in using ChatGPT")
        return 0
    if args[:3] == ["mcp", "list", "--json"]:
        if MODE == "mcp-list-fails":
            print("stub: config error", file=sys.stderr)
            return 1
        if MODE == "mcp-list-garbage":
            print("Name  Command\ndemo-server  node")
            return 0
        print(json.dumps(servers(top_disabled)))
        return 0
    if args and args[0] == "app-server":
        if "shell_tool" not in [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--disable"]:
            print("stub: refusing to start without --disable shell_tool", file=sys.stderr)
            return 3
        disabled = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--disable"]
        known = {s["name"] for s in servers(disabled)}
        off = {a.split(".")[1] for a in args if a.startswith("mcp_servers.") and a.endswith(".enabled=false")}
        if off - known:  # like real Codex: an override for a missing server has no transport
            print(f"Error: invalid transport\nin `mcp_servers.{sorted(off - known)[0]}`", file=sys.stderr)
            return 1
        if not {s["name"] for s in servers(disabled) if s["enabled"]} <= off:
            print("stub: refusing to start with MCP servers enabled", file=sys.stderr)
            return 3
        return serve()
    print(f"stub: unsupported {args}", file=sys.stderr)
    return 2


def locked_down(p):
    tools = p.get("dynamicTools") or []
    return (
        p.get("sandbox") == "read-only"
        and p.get("approvalPolicy") == "never"
        and p.get("ephemeral") is True
        and len(tools) == 1
        and tools[0].get("name") == "openskydive_commands"
        and (p.get("config") or {}).get("web_search") == "disabled"
    )


def serve():
    threads, turn_no, next_req = 0, 0, 1000
    while True:
        msg = read()
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if rid is None:
            continue  # notification (initialized) or a response we did not wait for
        if method == "initialize":
            ok = (params.get("capabilities") or {}).get("experimentalApi") is True
            out(
                {"id": rid, "result": {"userAgent": "codex-stub/0.0"}}
                if ok
                else {"id": rid, "error": {"code": -32600, "message": "dynamicTools needs experimentalApi"}}
            )
        elif method == "account/read":
            account = (
                None
                if MODE == "signed-out"
                else (
                    {"type": "apiKey"} if MODE == "api-key" else {"type": "chatgpt", "email": None, "planType": "plus"}
                )
            )
            out({"id": rid, "result": {"account": account, "requiresOpenaiAuth": True}})
        elif method == "mcpServerStatus/list":
            if MODE == "mcp-status-unsupported":
                out({"id": rid, "error": {"code": -32601, "message": "unknown method"}})
                continue
            off = [a.split(".")[1] for a in sys.argv if a.startswith("mcp_servers.") and a.endswith(".enabled=false")]
            data = [
                {"name": n, "tools": {}, "resources": [], "resourceTemplates": [], "authStatus": "unsupported"}
                for n in off
            ]
            if MODE == "mcp-still-on":
                data.append(
                    {
                        "name": "plugin-server",
                        "tools": {"send": {"name": "send"}},
                        "resources": [],
                        "resourceTemplates": [],
                        "authStatus": "unsupported",
                    }
                )
            if params.get("cursor") is None and len(data) > 1:  # two pages, to exercise pagination
                out({"id": rid, "result": {"data": data[:1], "nextCursor": "p2"}})
            else:
                out({"id": rid, "result": {"data": data[1:] if params.get("cursor") else data, "nextCursor": None}})
        elif method == "thread/start":
            if not locked_down(params):
                out({"id": rid, "error": {"code": -32600, "message": "stub: thread is not locked down"}})
                continue
            threads += 1
            tid = f"thr_{threads}"
            out({"id": rid, "result": {"thread": {"id": tid}, "model": "stub-model", "sandbox": {"type": "readOnly"}}})
            out({"method": "thread/started", "params": {"thread": {"id": tid}}})
        elif method == "turn/start":
            tid, turn_no = params["threadId"], turn_no + 1
            turn = f"turn_{turn_no}"
            out({"id": rid, "result": {"turn": {"id": turn, "status": "inProgress", "items": []}}})
            base = {"threadId": tid, "turnId": turn}
            out(
                {
                    "method": "turn/started",
                    "params": {**base, "turn": {"id": turn, "status": "inProgress", "items": []}},
                }
            )
            out(
                {
                    "method": "item/started",
                    "params": {**base, "startedAtMs": 0, "item": {"type": "userMessage", "id": "u1", "content": []}},
                }
            )
            if MODE == "hang":
                continue
            if MODE == "shell":
                out(
                    {
                        "method": "item/started",
                        "params": {
                            **base,
                            "startedAtMs": 0,
                            "item": {
                                "type": "commandExecution",
                                "id": "c1",
                                "command": "ls",
                                "commandActions": [],
                                "cwd": "/",
                                "status": "inProgress",
                            },
                        },
                    }
                )
                next_req += 1
                out(
                    {
                        "id": next_req,
                        "method": "item/commandExecution/requestApproval",
                        "params": {**base, "itemId": "c1", "command": "ls"},
                    }
                )
                continue
            if MODE == "text":
                for chunk in ["press cmd", "+t\n", 'done "typed as text"']:
                    out({"method": "item/agentMessage/delta", "params": {**base, "itemId": "a1", "delta": chunk}})
            else:
                lines = TURNS[min(turn_no - 1, len(TURNS) - 1)]
                next_req += 1
                out(
                    {
                        "method": "item/started",
                        "params": {
                            **base,
                            "startedAtMs": 0,
                            "item": {
                                "type": "dynamicToolCall",
                                "id": "d1",
                                "tool": "openskydive_commands",
                                "arguments": {"lines": lines},
                                "status": "inProgress",
                            },
                        },
                    }
                )
                out(
                    {
                        "id": next_req,
                        "method": "item/tool/call",
                        "params": {
                            **base,
                            "callId": "call_1",
                            "tool": "openskydive_commands",
                            "arguments": {"lines": lines},
                        },
                    }
                )
                while True:  # wait for OpenSkydive's answer to the tool call
                    reply = read()
                    if reply.get("id") == next_req and "method" not in reply:
                        break
                out({"method": "item/agentMessage/delta", "params": {**base, "itemId": "a1", "delta": "Queued."}})
            out(
                {
                    "method": "thread/tokenUsage/updated",
                    "params": {
                        **base,
                        "tokenUsage": {
                            "last": {
                                "inputTokens": 1200,
                                "outputTokens": 30,
                                "cachedInputTokens": 0,
                                "reasoningOutputTokens": 0,
                                "totalTokens": 1230,
                            },
                            "total": {
                                "inputTokens": 1200,
                                "outputTokens": 30,
                                "cachedInputTokens": 0,
                                "reasoningOutputTokens": 0,
                                "totalTokens": 1230,
                            },
                        },
                    },
                }
            )
            out(
                {
                    "method": "turn/completed",
                    "params": {"threadId": tid, "turn": {"id": turn, "status": "completed", "items": []}},
                }
            )
        elif method == "turn/interrupt":
            out({"id": rid, "result": {}})
            out(
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": params["threadId"],
                        "turn": {"id": params["turnId"], "status": "interrupted", "items": []},
                    },
                }
            )
        else:
            out({"id": rid, "error": {"code": -32601, "message": f"stub: {method} not supported"}})


if __name__ == "__main__":
    sys.exit(cli())
