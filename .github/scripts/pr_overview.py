"""Classify a PR and render its Task Overview comment.

  python pr_overview.py --changed changed.json --base-tasks base/tasks --pr-tasks pr/tasks --repo owner/name --sha <head> --author alice

changed.json is the PR's file list from the GitHub API ([{"filename", "status"}]).
Prints {"labels_add", "labels_remove", "task_dirs", "comment"} as JSON. The
task files are read as data and never executed.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path
from typing import Any

MARKER = "<!-- wmb-task-overview -->"
MANAGED = ("new task", "task fix", "task author", "model submission", "CI", "documentation")
CI_PREFIXES = (".github/", "ci_checks/", "rubrics/", "wmb/", "scripts/", "tests/")


def task_of(path: str) -> str | None:
    parts = Path(path).parts
    return "/".join(parts[:3]) if len(parts) >= 4 and parts[0] == "tasks" else None


def classify(changed: list[dict[str, Any]], base_tasks: Path, author: str, base_authors: dict[str, list[str]]) -> tuple[set[str], list[str]]:
    paths = [c["filename"] for c in changed]
    tasks = sorted({t for p in paths if (t := task_of(p))})
    labels: set[str] = set()
    if any(p.startswith(CI_PREFIXES) for p in paths):
        labels.add("CI")
    if any(p.startswith("docs/") or (p.endswith(".md") and "/" not in p) for p in paths):
        labels.add("documentation")
    if any(p.startswith("leaderboard/submissions/") for p in paths):
        labels.add("model submission")
    if tasks:
        new = [t for t in tasks if not (base_tasks.parent / t / "task.toml").is_file()]
        if new:
            labels.add("new task")
        else:
            labels.add("task fix")
            # authorship is read from the base branch so a PR cannot claim it by editing task.toml
            if author and all(author.lower() in [a.lower() for a in base_authors.get(t, [])] for t in tasks):
                labels.add("task author")
    return labels, tasks


def base_github_authors(base_tasks: Path, tasks: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for t in tasks:
        p = base_tasks.parent / t / "task.toml"
        if p.is_file():
            try:
                data = tomllib.loads(p.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError:
                continue
            out[t] = [str(a.get("github", "")) for a in data.get("task", {}).get("authors", []) if a.get("github")]
    return out


def tree(task_dir: Path, repo: str, sha: str, rel: str) -> list[str]:
    lines = []
    for p in sorted(task_dir.rglob("*")):
        if p.is_file():
            sub = p.relative_to(task_dir)
            lines.append(f"- [`{sub}`](https://github.com/{repo}/blob/{sha}/{rel}/{sub})")
    return lines


def render(tasks: list[str], pr_tasks: Path, repo: str, sha: str) -> str:
    out = [MARKER, "### Task Overview", ""]
    if not tasks:
        return "\n".join(out + ["This PR changes no task directories."]) + "\n"
    if len(tasks) > 1:
        out += [f"⚠️ This PR touches {len(tasks)} task directories. One task per PR, please: reviewers are assigned per task.", ""]
        out += [f"- `{t}`" for t in tasks]
        return "\n".join(out) + "\n"
    rel = tasks[0]
    d = pr_tasks.parent / rel
    if not (d / "task.toml").is_file():
        return "\n".join(out + [f"`{rel}` has no task.toml at this commit (deleted or not yet added)."]) + "\n"
    try:
        data = tomllib.loads((d / "task.toml").read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        return "\n".join(out + [f"`{rel}/task.toml` is not valid TOML: {exc}"]) + "\n"
    t, e, m, c = (data.get(k, {}) for k in ("task", "environment", "metric", "compute"))
    authors = ", ".join(f"{a.get('name', '?')} ({a.get('organization', '?')})" for a in t.get("authors", []))
    rows = [
        ("Name", f"`{t.get('name', '')}`"),
        ("Version", t.get("version", "")),
        ("Family / domain", f"{t.get('family', '')} / {t.get('domain', '')}"),
        ("Environment", f"{e.get('env_id', '')} ({e.get('observation', '')}; {e.get('action', '')})"),
        ("Model sees", ", ".join(f"`{k}`" for k in data.get("interface", {}).get("observation_keys", []))),
        ("Metric", f"{m.get('name', '')} ({m.get('direction', '')} is better)"),
        ("Compute", f"{c.get('gpus', '?')} GPU, at most {c.get('max_eval_gpu_hours', '?')} GPU-hours per model"),
        ("Authors", authors),
        ("Proposal", data.get("metadata", {}).get("proposal", "")),
    ]
    out += [f"**{t.get('title', rel)}**: {t.get('summary', '')}", "", "| | |", "|---|---|"]
    out += [f"| {k} | {v} |" for k, v in rows]
    out += ["", f"<details><summary>Files at <code>{sha[:12]}</code></summary>", "", *tree(d, repo, sha, rel), "", "</details>"]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--changed", required=True)
    ap.add_argument("--base-tasks", required=True)
    ap.add_argument("--pr-tasks", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--author", default="")
    ap.add_argument("--current-labels", default="[]")
    args = ap.parse_args(argv)

    changed = json.loads(Path(args.changed).read_text())
    base_tasks, pr_tasks = Path(args.base_tasks), Path(args.pr_tasks)
    tasks = sorted({t for c in changed if (t := task_of(c["filename"]))})
    labels, tasks = classify(changed, base_tasks, args.author, base_github_authors(base_tasks, tasks))
    current = set(json.loads(args.current_labels))
    result = {
        "labels_add": sorted(labels - current),
        "labels_remove": sorted((current & set(MANAGED)) - labels),
        "task_dirs": tasks,
        "comment": render(tasks, pr_tasks, args.repo, args.sha),
    }
    json.dump(result, sys.stdout, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
