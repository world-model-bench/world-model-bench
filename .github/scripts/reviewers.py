"""Reviewer slots, least-loaded picking, and review-driven label changes.

A task PR has three slots, as in Terminal-Bench-Science: a domain reviewer
(matched to the task's domain folder) and a technical reviewer, assigned
together once the static checks pass and reviewing in parallel, then a final
reviewer once both approve. The slot holders live in a hidden marker comment
so that only an approval from the person holding a slot moves its label.

Everything here is pure: the workflows fetch state with `gh`, pass it in as
JSON, and apply the returned actions.

  python reviewers.py pick --pool .github/reviewer-pool.yml --domain navigation --load load.json --author alice --exclude bob
  python reviewers.py on-review --event event.json --marker-body marker.txt --labels labels.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

SLOTS = ("domain", "technical", "final")
SLOT_LABEL = {"domain": "domain review ✅", "technical": "technical review ✅", "final": "final review ✅"}
WAITING_AUTHOR = "waiting on author"
WAITING_REVIEWER = "waiting on reviewer"
MARKER_RE = re.compile(r"<!-- wmb-reviewer-slots: (\{.*?\}) -->", re.S)


# ---- slot marker -------------------------------------------------------------

def read_marker(body: str) -> dict[str, str | None]:
    m = MARKER_RE.search(body or "")
    slots = json.loads(m.group(1)) if m else {}
    return {s: slots.get(s) for s in SLOTS}


def write_marker(slots: dict[str, str | None]) -> str:
    clean = {s: slots.get(s) for s in SLOTS}
    rows = [f"| {s} | {'@' + h if h else '—'} |" for s, h in clean.items()]
    return "\n".join(
        [
            f"<!-- wmb-reviewer-slots: {json.dumps(clean, sort_keys=True)} -->",
            "### Reviewers",
            "",
            "| Slot | Reviewer |",
            "|---|---|",
            *rows,
            "",
            "Domain and technical review run in parallel. The final reviewer is assigned when both approve.",
        ]
    )


# ---- picking -----------------------------------------------------------------

def load_pool(path: str | Path) -> dict[str, Any]:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def candidates_for(pool: dict[str, Any], slot: str, domain: str = "") -> list[str]:
    """The candidate list for a slot, with Terminal-Bench-Science's fallback chain."""
    if slot == "domain":
        chain = [(pool.get("reviewers_by_domain") or {}).get(domain) or [], pool.get("reviewers_domain_backup") or [], pool.get("reviewers_technical") or []]
    elif slot == "technical":
        chain = [pool.get("reviewers_technical") or []]
    elif slot == "final":
        chain = [pool.get("reviewers_final") or []]
    else:
        raise ValueError(f"unknown slot {slot!r}")
    chain.append(pool.get("maintainers") or [])
    for group in chain:
        if group:
            return [str(h).lstrip("@") for h in group]
    return []


def pick(candidates: list[str], load: dict[str, int], exclude: set[str]) -> str | None:
    """Least-loaded candidate not excluded; ties go to list order, which is stable."""
    eligible = [c for c in candidates if c.lower() not in {e.lower() for e in exclude}]
    if not eligible:
        return None
    return min(eligible, key=lambda c: (load.get(c, 0), candidates.index(c)))


def assign_parallel(pool: dict[str, Any], domain: str, load: dict[str, int], author: str, slots: dict[str, str | None]) -> dict[str, str | None]:
    """Fill empty domain and technical slots; keep anyone already holding one."""
    slots = dict(slots)
    taken = {author} | {h for h in slots.values() if h}
    if not slots.get("domain"):
        slots["domain"] = pick(candidates_for(pool, "domain", domain), load, taken)
        if slots["domain"]:
            taken.add(slots["domain"])
    if not slots.get("technical"):
        slots["technical"] = pick(candidates_for(pool, "technical"), load, taken)
    return slots


# ---- review events -------------------------------------------------------------

def on_review(event: dict[str, Any], slots: dict[str, str | None], labels: list[str], pool: dict[str, Any], load: dict[str, int]) -> dict[str, Any]:
    """Return {"add": [...], "remove": [...], "slots": {...}, "request": [...]} for a submitted review.

    event: {"state": "approved"|"changes_requested"|"commented", "reviewer": "...", "author": "..."}
    """
    state = str(event.get("state", "")).lower()
    reviewer = str(event.get("reviewer", "")).lstrip("@")
    author = str(event.get("author", "")).lstrip("@")
    add: set[str] = set()
    remove: set[str] = set()
    request: list[str] = []
    slots = dict(slots)
    slot = next((s for s, h in slots.items() if h and h.lower() == reviewer.lower()), None)

    if state == "changes_requested":
        add.add(WAITING_AUTHOR)
        remove.add(WAITING_REVIEWER)
        if slot:  # a later changes-request voids the same reviewer's earlier approval
            remove.add(SLOT_LABEL[slot])
    elif state == "approved" and slot:
        add.add(SLOT_LABEL[slot])
        have = (set(labels) | add) - remove
        if slot == "final":
            remove.update({WAITING_REVIEWER, WAITING_AUTHOR})
        elif SLOT_LABEL["domain"] in have and SLOT_LABEL["technical"] in have and not slots.get("final"):
            exclude = {author, slots.get("domain") or "", slots.get("technical") or ""}
            final = pick(candidates_for(pool, "final"), load, exclude)
            if final:
                slots["final"] = final
                request.append(final)
    # an approval from someone without a slot changes nothing: drive-by approvals do not count
    return {"add": sorted(add - set(labels)), "remove": sorted(remove & set(labels)), "slots": slots, "request": request}


def reassign(pool: dict[str, Any], slot: str, domain: str, load: dict[str, int], author: str, slots: dict[str, str | None], to: str = "") -> dict[str, Any]:
    """Move one slot to `to`, or to the least-loaded eligible candidate.

    The outgoing holder, the author and the other slot holders are excluded,
    so a reassignment never doubles anyone up. The slot's approval label is
    removed: the new reviewer has not approved anything yet.
    """
    if slot not in SLOTS:
        raise ValueError(f"unknown slot {slot!r}")
    slots = dict(slots)
    old = slots.get(slot)
    others = {h for s, h in slots.items() if h and s != slot}
    exclude = {author} | others | ({old} if old else set())
    new = to.lstrip("@") if to else pick(candidates_for(pool, slot, domain), load, exclude)
    if new and new.lower() in {e.lower() for e in {author} | others}:
        raise ValueError(f"@{new} is the author or already holds another slot")
    slots[slot] = new
    return {"slots": slots, "old": old, "new": new, "remove": [SLOT_LABEL[slot]], "request": [new] if new else []}


def on_review_requested(labels: list[str]) -> dict[str, Any]:
    return {"add": [] if WAITING_REVIEWER in labels else [WAITING_REVIEWER], "remove": [WAITING_AUTHOR] if WAITING_AUTHOR in labels else []}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("assign")
    a.add_argument("--pool", required=True)
    a.add_argument("--domain", required=True)
    a.add_argument("--load", required=True, help="JSON {handle: open review requests}")
    a.add_argument("--author", required=True)
    a.add_argument("--marker-body", default="", help="file holding the current marker comment, if any")
    r = sub.add_parser("on-review")
    r.add_argument("--pool", required=True)
    r.add_argument("--event", required=True)
    r.add_argument("--marker-body", required=True)
    r.add_argument("--labels", required=True)
    r.add_argument("--load", required=True)
    ra = sub.add_parser("reassign")
    ra.add_argument("--pool", required=True)
    ra.add_argument("--slot", required=True, choices=SLOTS)
    ra.add_argument("--domain", default="")
    ra.add_argument("--load", required=True)
    ra.add_argument("--author", required=True)
    ra.add_argument("--marker-body", required=True)
    ra.add_argument("--to", default="")
    q = sub.add_parser("on-review-requested")
    q.add_argument("--labels", required=True)
    p = sub.add_parser("pick")
    p.add_argument("--pool", required=True)
    p.add_argument("--slot", required=True, choices=SLOTS)
    p.add_argument("--domain", default="")
    p.add_argument("--load", required=True)
    p.add_argument("--exclude", action="append", default=[])
    args = ap.parse_args(argv)

    def read_json(path: str) -> Any:
        return json.loads(Path(path).read_text() or "null")

    def read_text(path: str) -> str:
        return Path(path).read_text() if path and Path(path).exists() else ""

    if args.cmd == "assign":
        slots = assign_parallel(load_pool(args.pool), args.domain, read_json(args.load) or {}, args.author, read_marker(read_text(args.marker_body)))
        out = {"slots": slots, "marker": write_marker(slots), "request": [h for s, h in slots.items() if h and s != "final"]}
    elif args.cmd == "on-review":
        slots = read_marker(read_text(args.marker_body))
        out = on_review(read_json(args.event), slots, read_json(args.labels) or [], load_pool(args.pool), read_json(args.load) or {})
        out["marker"] = write_marker(out["slots"])
    elif args.cmd == "reassign":
        out = reassign(load_pool(args.pool), args.slot, args.domain, read_json(args.load) or {}, args.author, read_marker(read_text(args.marker_body)), args.to)
        out["marker"] = write_marker(out["slots"])
    elif args.cmd == "on-review-requested":
        out = on_review_requested(read_json(args.labels) or [])
    else:
        cands = candidates_for(load_pool(args.pool), args.slot, args.domain)
        out = {"pick": pick(cands, read_json(args.load) or {}, set(args.exclude))}
    json.dump(out, sys.stdout, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
