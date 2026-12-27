"""GitHub Discussions helpers for the proposal workflows.

Discussions have no REST API for comments or labels, so these go through
GraphQL with `gh api graphql`. Each subcommand is one small operation:

  python discussion.py get --repo o/r --number 12                      # JSON: id, title, body, url, author, category, labels
  python discussion.py upsert-comment --repo o/r --number 12 --marker '<!-- x -->' --body-file c.md
  python discussion.py label --repo o/r --number 12 --add "proposal-approved ✅" --remove "proposal-declined ❌"

The bot's own comment is found by marker AND author, so a comment someone
else writes with the same marker is never edited or trusted.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from wmb.constants import CANARY_GUID  # noqa: E402

BOT_LOGINS = {"github-actions", "github-actions[bot]"}
Runner = Callable[[str, dict[str, Any]], dict[str, Any]]


def gh_graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    args = ["gh", "api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        if isinstance(v, list):  # gh encodes arrays as repeated key[]=value
            for item in v:
                args += ["-f", f"{k}[]={item}"]
        else:
            args += ["-F" if isinstance(v, int) else "-f", f"{k}={v}"]
    out = subprocess.run(args, check=True, capture_output=True, text=True).stdout
    data = json.loads(out)
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"]))
    return data["data"]


GET = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    id
    discussion(number: $number) {
      id title body url
      author { login }
      category { name slug }
      labels(first: 50) { nodes { name } }
      comments(last: 100) { nodes { id body author { login } } }
    }
  }
}"""


def get(repo: str, number: int, run: Runner = gh_graphql) -> dict[str, Any]:
    owner, name = repo.split("/", 1)
    d = run(GET, {"owner": owner, "name": name, "number": number})["repository"]["discussion"]
    if d is None:
        raise LookupError(f"discussion #{number} not found in {repo}")
    return {
        "id": d["id"],
        "title": d["title"],
        "body": d["body"],
        "url": d["url"],
        "author": (d.get("author") or {}).get("login", ""),
        "category": (d.get("category") or {}).get("name", ""),
        "labels": [n["name"] for n in d["labels"]["nodes"]],
        "comments": d["comments"]["nodes"],
    }


def bot_comment(comments: list[dict[str, Any]], marker: str) -> dict[str, Any] | None:
    mine = [c for c in comments if (c.get("author") or {}).get("login") in BOT_LOGINS and marker in (c.get("body") or "")]
    return mine[-1] if mine else None


def with_canary(body: str) -> str:
    return body if CANARY_GUID in body else body.rstrip("\n") + f"\n\n<!-- canary GUID {CANARY_GUID} -->\n"


def upsert_comment(repo: str, number: int, marker: str, body: str, run: Runner = gh_graphql) -> str:
    d = get(repo, number, run)
    body = with_canary(body)
    existing = bot_comment(d["comments"], marker)
    if existing:
        run("mutation($id: ID!, $body: String!) { updateDiscussionComment(input: {commentId: $id, body: $body}) { comment { id } } }", {"id": existing["id"], "body": body})
        return f"updated {existing['id']}"
    run("mutation($id: ID!, $body: String!) { addDiscussionComment(input: {discussionId: $id, body: $body}) { comment { id } } }", {"id": d["id"], "body": body})
    return "created"


def label_ids(repo: str, names: list[str], run: Runner = gh_graphql) -> list[str]:
    owner, name = repo.split("/", 1)
    ids = []
    for n in names:
        lab = run("query($owner: String!, $name: String!, $label: String!) { repository(owner: $owner, name: $name) { label(name: $label) { id } } }", {"owner": owner, "name": name, "label": n})["repository"]["label"]
        if lab is None:
            raise LookupError(f"label {n!r} does not exist; run scripts/setup_repo.sh")
        ids.append(lab["id"])
    return ids


def set_labels(repo: str, number: int, add: list[str], remove: list[str], run: Runner = gh_graphql) -> dict[str, list[str]]:
    d = get(repo, number, run)
    have = set(d["labels"])
    add = [a for a in add if a not in have]
    remove = [r for r in remove if r in have]
    if add:
        run("mutation($id: ID!, $labels: [ID!]!) { addLabelsToLabelable(input: {labelableId: $id, labelIds: $labels}) { clientMutationId } }", {"id": d["id"], "labels": label_ids(repo, add, run)})
    if remove:
        run("mutation($id: ID!, $labels: [ID!]!) { removeLabelsFromLabelable(input: {labelableId: $id, labelIds: $labels}) { clientMutationId } }", {"id": d["id"], "labels": label_ids(repo, remove, run)})
    return {"added": add, "removed": remove}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("get", "upsert-comment", "label"):
        p = sub.add_parser(name)
        p.add_argument("--repo", required=True)
        p.add_argument("--number", required=True, type=int)
        if name == "upsert-comment":
            p.add_argument("--marker", required=True)
            p.add_argument("--body-file", required=True)
        if name == "label":
            p.add_argument("--add", action="append", default=[])
            p.add_argument("--remove", action="append", default=[])
    args = ap.parse_args(argv)
    if args.cmd == "get":
        d = get(args.repo, args.number)
        d.pop("comments")
        print(json.dumps(d, ensure_ascii=False))
    elif args.cmd == "upsert-comment":
        print(upsert_comment(args.repo, args.number, args.marker, Path(args.body_file).read_text(encoding="utf-8")))
    else:
        print(json.dumps(set_labels(args.repo, args.number, args.add, args.remove), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
