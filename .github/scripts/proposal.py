"""Parse a task-proposal discussion and decide what the bot does with it.

A proposal is a GitHub Discussion created from the form in
.github/DISCUSSION_TEMPLATE/task-proposals.yml. GitHub renders form answers
as "### <label>" headings followed by the answer, which is what we parse.

  python proposal.py parse --body body.md
  python proposal.py command --comment comment.txt
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from commands import find_command  # noqa: E402
from wmb.constants import DOMAINS  # noqa: E402

DOMAIN_LABEL = "Domain"
APPROVED = "proposal-approved ✅"
DECLINED = "proposal-declined ❌"


def parse_form(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    current = None
    buf: list[str] = []
    for line in (body or "").splitlines():
        m = re.match(r"^###\s+(.+?)\s*$", line)
        if m:
            if current is not None:
                fields[current] = "\n".join(buf).strip()
            current, buf = m.group(1), []
        elif current is not None:
            buf.append(line)
    if current is not None:
        fields[current] = "\n".join(buf).strip()
    return {k: ("" if v == "_No response_" else v) for k, v in fields.items()}


def domain_slug(answer: str) -> str | None:
    """Accept the slug or the display name, case-insensitively."""
    a = answer.strip().lower()
    for slug, display in DOMAINS.items():
        if a in (slug, display.lower()) or a.startswith(slug + " ") or a.startswith(display.lower()):
            return slug
    return None


def parse_command(comment: str) -> dict[str, str] | None:
    """Recognize maintainer commands on a proposal: /review, /approve, /decline <reason>."""
    found = find_command(comment, ["review", "approve", "decline"])
    if not found:
        return None
    return {"command": found["command"], "reason": found["args"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("parse")
    p.add_argument("--body", required=True)
    c = sub.add_parser("command")
    c.add_argument("--comment", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "parse":
        fields = parse_form(Path(args.body).read_text())
        out = {"fields": fields, "domain": domain_slug(fields.get(DOMAIN_LABEL, ""))}
    else:
        out = parse_command(Path(args.comment).read_text()) or {}
    json.dump(out, sys.stdout, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
