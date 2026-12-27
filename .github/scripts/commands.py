"""Find a maintainer slash command in a comment.

As in Terminal-Bench-Science, a command counts only when the commenter wrote
it as prose. Text that quotes or shows a command does not run it: fenced
code blocks, blockquotes (re-quoting a comment must not re-run it) and
inline code spans (writing `/validate` to talk about it) are stripped first.
A command must start a line and be a whole word (`/validate`, not
`/validated`).

  python commands.py --comment comment.txt --allow review,validate,attack
prints {"command": "validate", "args": "..."} or {}.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def sanitize(body: str) -> str:
    out: list[str] = []
    fenced = False
    for line in (body or "").splitlines():
        if re.match(r"^\s*(```|~~~)", line):
            fenced = not fenced
            continue
        if fenced or re.match(r"^\s*>", line):
            continue
        out.append(re.sub(r"`[^`]*`", "", line))
    return "\n".join(out)


def find_command(body: str, allowed: list[str]) -> dict[str, str] | None:
    """The first allowed command that starts a line of the sanitized body."""
    names = "|".join(re.escape(a) for a in allowed)
    for line in sanitize(body).splitlines():
        m = re.match(rf"^\s*/({names})(?=\s|$)\s*(.*)$", line)
        if m:
            return {"command": m.group(1), "args": m.group(2).strip()}
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--comment", required=True, help="file holding the comment body")
    ap.add_argument("--allow", required=True, help="comma-separated command names, without the slash")
    args = ap.parse_args(argv)
    found = find_command(Path(args.comment).read_text(encoding="utf-8"), [a for a in args.allow.split(",") if a])
    json.dump(found or {}, sys.stdout)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
