"""Print a Meitapo chat (from the app or an eval round) compactly, for reading why it failed.

Usage: python3 transcript.py CHAT.json [--full]
Without --full, long texts are cut to their first lines.
"""

from __future__ import annotations

import json
import sys

CUT = 400  # characters of a long text shown without --full


def short(text: str, full: bool) -> str:
    text = (text or "").strip()
    return text if full or len(text) <= CUT else text[:CUT].rstrip() + " [...]"


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--full"]
    if len(args) != 1:
        print(__doc__.strip())
        return 2
    full = "--full" in sys.argv
    with open(args[0], encoding="utf-8") as f:
        chat = json.load(f)
    for number, message in enumerate(chat.get("messages", [])):
        role, kind = message.get("role", ""), message.get("kind") or ""
        head = f"#{number} {role}" + (f" [{kind}]" if kind else "")
        if message.get("status") not in (None, "done"):
            head += f" status={message['status']}"
        print(head)
        if message.get("detail"):
            print(f"   detail: {json.dumps(message['detail'], ensure_ascii=False)[:CUT]}")
        if (message.get("content") or "").strip():
            print("   " + short(message["content"], full).replace("\n", "\n   "))
        for call in message.get("tool_calls", []):
            print(f"   → {call.get('name')} {call.get('arguments')} [{call.get('status')}]")
            if (call.get("output") or "").strip():
                print("     " + short(call["output"], full).replace("\n", "\n     "))
        if message.get("error"):
            print(f"   error: {message['error']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
