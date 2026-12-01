"""Deny every Antigravity tool except the pinned container executor and finish."""

import json
import sys


def allowed(proposed):
    name = proposed.get("name")
    args = proposed.get("args")
    return name == "finish" or (
        name == "call_mcp_tool"
        and isinstance(args, dict)
        and args.get("ServerName") == "gtoc"
        and args.get("ToolName") == "exec"
    )


if __name__ == "__main__":
    proposed = json.load(sys.stdin).get("toolCall", {})
    permit = allowed(proposed)
    with open(sys.argv[1], "a") as out:
        print(json.dumps({"tool": proposed.get("name"), "allowed": permit}), file=out)
    print(json.dumps({
        "decision": "allow" if permit else "deny",
        "reason": "Use the benchmark gtoc MCP executor for all task I/O and commands.",
    }))
