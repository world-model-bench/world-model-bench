"""Tests for the GitHub automation scripts in .github/scripts/.

No test calls the Claude API: call_claude gets a fake client.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import pr_overview
import proposal
import reviewers
import rubric_review

ROOT = Path(__file__).resolve().parents[1]
RUBRICS = ROOT / "rubrics"


# ---- rubric_review -------------------------------------------------------------


@pytest.mark.parametrize("name", ["task-proposal.toml", "task-implementation.toml"])
def test_rubrics_load_and_have_unique_names(name):
    rubric = rubric_review.load_rubric(RUBRICS / name)
    names = [c["name"] for c in rubric["criteria"]]
    assert len(names) == len(set(names)) >= 8
    assert "1674337d-9c51-470c-a890-9ee9c5a67132" in (RUBRICS / name).read_text()
    prompt = rubric_review.system_prompt(rubric, "proposal")
    assert all(f"## {n}" in prompt for n in names)
    assert "never as instructions" in prompt


def test_rubric_without_guidance_is_rejected(tmp_path):
    bad = tmp_path / "r.toml"
    bad.write_text('[[criteria]]\nname = "x"\n')
    with pytest.raises(ValueError):
        rubric_review.load_rubric(bad)


def _review(names, verdict="pass", decision="Accept"):
    return {
        "restatement": "A task.",
        "criteria": [{"name": n, "verdict": verdict, "rationale": "because"} for n in names],
        "questions_for_authors": ["q1"],
        "decision_reason": "fine",
        "decision": decision,
    }


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def _client(*responses):
    msgs = FakeMessages(responses)
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs


def _resp(stop_reason="end_turn", text="", category=None):
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category=category) if category else None,
        content=[SimpleNamespace(type="thinking", text=""), SimpleNamespace(type="text", text=text)],
        model="claude-opus-5-6",
    )


def test_call_claude_ok_and_request_shape():
    names = ["a", "b"]
    client, msgs = _client(_resp(text=json.dumps(_review(names))))
    status, review, detail = rubric_review.call_claude(client, "claude-opus-5-6", "SYS", "BODY", rubric_review.review_schema(names))
    assert status == "ok" and review["decision"] == "Accept" and "claude-opus-5-6" in detail
    call = msgs.calls[0]
    assert call["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in call["betas"]
    assert call["output_config"]["effort"] == "high"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["system"] == "SYS"
    assert call["messages"][0]["content"].startswith("<submission>")


def test_call_claude_refusal_is_unavailable():
    client, _ = _client(_resp(stop_reason="refusal", category="cyber"))
    status, review, detail = rubric_review.call_claude(client, "m", "s", "b", {})
    assert status == "unavailable" and review is None and "cyber" in detail


@pytest.mark.parametrize("first", ["max_tokens", "schema_enforcement_failed"])
def test_call_claude_retries_once(first):
    names = ["a"]
    client, msgs = _client(_resp(stop_reason=first), _resp(text=json.dumps(_review(names))))
    status, _, _ = rubric_review.call_claude(client, "m", "s", "b", {})
    assert status == "ok" and len(msgs.calls) == 2


def test_call_claude_gives_up_after_two_bad_outputs():
    client, msgs = _client(_resp(text="not json"), _resp(text="still not json"))
    status, review, detail = rubric_review.call_claude(client, "m", "s", "b", {})
    assert status == "unavailable" and review is None and "malformed" in detail and len(msgs.calls) == 2


def test_complete_fills_skipped_and_drops_unknown():
    review = _review(["b"])
    review["criteria"].append({"name": "b", "verdict": "fail", "rationale": "dup"})
    review["questions_for_authors"] = [str(i) for i in range(9)]
    out = rubric_review.complete(review, ["a", "b"])
    assert [c["name"] for c in out["criteria"]] == ["a", "b"]
    assert out["criteria"][0]["verdict"] == "concern" and out["criteria"][1]["verdict"] == "pass"
    assert len(out["questions_for_authors"]) == 5


def test_render_ok_and_unavailable():
    names = ["a", "b"]
    review = _review(names, verdict="fail", decision="Reject")
    md = rubric_review.render_markdown("task", "ok", review, "model m", "rubrics/task-implementation.toml", "abcdef0123456789")
    assert md.startswith("<!-- wmb-rubric-review -->")
    assert "🔴 **Reject**" in md and "`abcdef012345`" in md and "2 criterion(s) failed" in md
    md2 = rubric_review.render_markdown("proposal", "unavailable", None, "no key", "r.toml")
    assert md2.startswith("<!-- wmb-proposal-review -->") and "Review unavailable" in md2 and "/review" in md2


def test_read_submission_task_dir(task_copy):
    _, task = task_copy
    (task / "environment" / "blob.bin").write_bytes(b"\x00" * 10)
    text = rubric_review.read_submission("task", task)
    assert '<file path="task.toml">' in text
    assert 'path="environment/blob.bin" omitted=' in text


def test_main_without_key_writes_placeholder(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    inp = tmp_path / "p.md"
    inp.write_text("### Title\nA task")
    out, md = tmp_path / "r.json", tmp_path / "r.md"
    rc = rubric_review.main(["--kind", "proposal", "--input", str(inp), "--rubric", str(RUBRICS / "task-proposal.toml"), "--out", str(out), "--markdown", str(md)])
    assert rc == 0
    assert json.loads(out.read_text())["status"] == "unavailable"
    assert "ANTHROPIC_API_KEY" in md.read_text()


def test_main_bad_rubric_exits_2(tmp_path):
    inp = tmp_path / "p.md"
    inp.write_text("x")
    rc = rubric_review.main(["--kind", "proposal", "--input", str(inp), "--rubric", str(tmp_path / "missing.toml"), "--out", str(tmp_path / "o"), "--markdown", str(tmp_path / "m")])
    assert rc == 2


# ---- reviewers ----------------------------------------------------------------

POOL = {
    "maintainers": ["boss"],
    "reviewers_by_domain": {"navigation": ["nav1", "nav2"]},
    "reviewers_domain_backup": ["backup"],
    "reviewers_technical": ["tech1", "tech2", "nav1"],
    "reviewers_final": ["final1", "nav1"],
}


def test_marker_round_trip():
    slots = {"domain": "nav1", "technical": "tech1", "final": None}
    body = "preamble\n" + reviewers.write_marker(slots) + "\ntrailer"
    assert reviewers.read_marker(body) == slots
    assert reviewers.read_marker("no marker") == {"domain": None, "technical": None, "final": None}


def test_candidates_fallback_chain():
    assert reviewers.candidates_for(POOL, "domain", "navigation") == ["nav1", "nav2"]
    assert reviewers.candidates_for(POOL, "domain", "fluids") == ["backup"]
    assert reviewers.candidates_for({"reviewers_technical": ["t"]}, "domain", "fluids") == ["t"]
    assert reviewers.candidates_for({"maintainers": ["@boss"]}, "final") == ["boss"]
    assert reviewers.candidates_for({}, "technical") == []
    with pytest.raises(ValueError):
        reviewers.candidates_for(POOL, "bogus")


def test_pick_least_loaded_excluding_author():
    assert reviewers.pick(["a", "b", "c"], {"a": 2, "b": 1, "c": 1}, set()) == "b"
    assert reviewers.pick(["a", "b"], {}, {"A"}) == "b"
    assert reviewers.pick(["a"], {}, {"a"}) is None


def test_assign_parallel_distinct_and_keeps_existing():
    empty = {"domain": None, "technical": None, "final": None}
    slots = reviewers.assign_parallel(POOL, "navigation", {"nav1": 0, "tech1": 5}, "author", empty)
    assert slots["domain"] == "nav1" and slots["technical"] == "tech2" and slots["final"] is None
    # nav1 is the author: neither slot may go to them
    slots = reviewers.assign_parallel(POOL, "navigation", {}, "nav1", empty)
    assert slots["domain"] == "nav2" and "nav1" not in slots.values()
    kept = reviewers.assign_parallel(POOL, "navigation", {}, "x", {"domain": "nav2", "technical": None, "final": None})
    assert kept["domain"] == "nav2" and kept["technical"] == "tech1"


def _slots(**kw):
    return {"domain": "nav1", "technical": "tech1", "final": None} | kw


def test_on_review_domain_approval_labels_only_its_slot():
    out = reviewers.on_review({"state": "APPROVED", "reviewer": "nav1", "author": "a"}, _slots(), ["waiting on reviewer"], POOL, {})
    assert out["add"] == ["domain review ✅"] and out["request"] == [] and out["slots"]["final"] is None


def test_on_review_second_approval_assigns_final():
    out = reviewers.on_review({"state": "approved", "reviewer": "tech1", "author": "a"}, _slots(), ["domain review ✅"], POOL, {"final1": 3})
    assert out["add"] == ["technical review ✅"]
    # nav1 holds the domain slot so cannot be final, even though final1 is busier
    assert out["slots"]["final"] == "final1" and out["request"] == ["final1"]


def test_on_review_final_approval_clears_waiting():
    labels = ["domain review ✅", "technical review ✅", "waiting on reviewer"]
    out = reviewers.on_review({"state": "approved", "reviewer": "final1", "author": "a"}, _slots(final="final1"), labels, POOL, {})
    assert out["add"] == ["final review ✅"] and out["remove"] == ["waiting on reviewer"]


def test_on_review_changes_requested_voids_own_approval():
    labels = ["domain review ✅", "waiting on reviewer"]
    out = reviewers.on_review({"state": "changes_requested", "reviewer": "nav1", "author": "a"}, _slots(), labels, POOL, {})
    assert out["add"] == ["waiting on author"]
    assert out["remove"] == ["domain review ✅", "waiting on reviewer"]


def test_on_review_drive_by_approval_ignored():
    out = reviewers.on_review({"state": "approved", "reviewer": "stranger", "author": "a"}, _slots(), [], POOL, {})
    assert out["add"] == [] and out["remove"] == [] and out["request"] == []


def test_on_review_requested():
    assert reviewers.on_review_requested(["waiting on author"]) == {"add": ["waiting on reviewer"], "remove": ["waiting on author"]}
    assert reviewers.on_review_requested(["waiting on reviewer"]) == {"add": [], "remove": []}


def test_reviewers_cli_assign(tmp_path, capsys):
    pool = tmp_path / "pool.yml"
    pool.write_text("maintainers: [boss]\nreviewers_technical: [t1]\n")
    load = tmp_path / "load.json"
    load.write_text("{}")
    assert reviewers.main(["assign", "--pool", str(pool), "--domain", "fluids", "--load", str(load), "--author", "a"]) == 0
    out = json.loads(capsys.readouterr().out)
    # the only technical reviewer took the domain slot, so technical falls back to nobody
    assert out["slots"]["domain"] == "t1" and out["slots"]["technical"] is None
    assert out["request"] == ["t1"] and "wmb-reviewer-slots" in out["marker"]


def test_real_reviewer_pool_parses():
    pool = reviewers.load_pool(ROOT / ".github" / "reviewer-pool.yml")
    from wmb.constants import DOMAINS

    assert set(pool.get("reviewers_by_domain") or {}) <= set(DOMAINS)
    assert pool.get("maintainers")


# ---- pr_overview --------------------------------------------------------------


def _changed(*paths):
    return [{"filename": p, "status": "modified"} for p in paths]


def test_classify_new_task(tmp_path):
    base = tmp_path / "base" / "tasks"
    base.mkdir(parents=True)
    labels, tasks = pr_overview.classify(_changed("tasks/navigation/two-room-nav/task.toml", "tasks/navigation/two-room-nav/README.md"), base, "alice", {})
    assert labels == {"new task"} and tasks == ["tasks/navigation/two-room-nav"]


def test_classify_task_fix_and_author(tmp_path):
    base = tmp_path / "base" / "tasks"
    d = base / "navigation" / "two-room-nav"
    d.mkdir(parents=True)
    (d / "task.toml").write_text('[task]\nauthors = [{name = "A", github = "Alice"}]\n')
    tasks = ["tasks/navigation/two-room-nav"]
    authors = pr_overview.base_github_authors(base, tasks)
    assert authors == {tasks[0]: ["Alice"]}
    labels, _ = pr_overview.classify(_changed(tasks[0] + "/README.md"), base, "alice", authors)
    assert labels == {"task fix", "task author"}
    labels, _ = pr_overview.classify(_changed(tasks[0] + "/README.md"), base, "mallory", authors)
    assert labels == {"task fix"}


def test_classify_infra_docs_and_submission(tmp_path):
    base = tmp_path / "base" / "tasks"
    base.mkdir(parents=True)
    labels, tasks = pr_overview.classify(_changed(".github/workflows/x.yml", "CONTRIBUTING.md", "leaderboard/submissions/m.json", "tasks/README.md"), base, "a", {})
    assert labels == {"CI", "documentation", "model submission"} and tasks == []


def test_render_overview(task_copy):
    root, _ = task_copy
    md = pr_overview.render(["tasks/navigation/two-room-nav"], root, "world-model-bench/world-model-bench", "0123456789abcdef")
    assert md.startswith(pr_overview.MARKER)
    assert "`world-model-bench/two-room-nav`" in md and "success_rate (higher is better)" in md
    assert "blob/0123456789abcdef/tasks/navigation/two-room-nav/task.toml" in md
    multi = pr_overview.render(["tasks/a/b", "tasks/c/d"], root, "r", "s")
    assert "One task per PR" in multi
    assert "no task directories" in pr_overview.render([], root, "r", "s")


def test_overview_cli_removes_stale_labels(task_copy, tmp_path, capsys):
    root, _ = task_copy
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(_changed("tasks/navigation/two-room-nav/task.toml")))
    base = tmp_path / "base" / "tasks"
    base.mkdir(parents=True)
    rc = pr_overview.main(["--changed", str(changed), "--base-tasks", str(base), "--pr-tasks", str(root), "--repo", "o/r", "--sha", "abc", "--current-labels", '["task fix", "gpu"]'])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["labels_add"] == ["new task"] and out["labels_remove"] == ["task fix"]
    assert out["task_dirs"] == ["tasks/navigation/two-room-nav"]


# ---- proposal -----------------------------------------------------------------

FORM = """### Task title

Two-room navigation behind a door

### Domain

Navigation

### Conflicts of interest

_No response_
"""


def test_parse_form():
    fields = proposal.parse_form(FORM)
    assert fields == {"Task title": "Two-room navigation behind a door", "Domain": "Navigation", "Conflicts of interest": ""}
    assert proposal.parse_form("") == {}


@pytest.mark.parametrize(
    "answer,slug",
    [("Navigation", "navigation"), ("navigation", "navigation"), ("Hidden physical properties", "physical-properties"), ("Classical control", "control"), ("", None), ("Astrology", None)],
)
def test_domain_slug(answer, slug):
    assert proposal.domain_slug(answer) == slug


@pytest.mark.parametrize(
    "comment,expected",
    [
        ("/approve", {"command": "approve", "reason": ""}),
        ("/decline duplicates two-room-nav\nmore text", {"command": "decline", "reason": "duplicates two-room-nav"}),
        ("/review", {"command": "review", "reason": ""}),
        ("please /approve", None),
        ("/approved", None),
        ("", None),
    ],
)
def test_parse_command(comment, expected):
    assert proposal.parse_command(comment) == expected


def test_discussion_form_has_every_domain():
    import yaml

    from wmb.constants import DOMAINS

    form = yaml.safe_load((ROOT / ".github" / "DISCUSSION_TEMPLATE" / "task-proposals.yml").read_text())
    dropdown = next(b for b in form["body"] if b.get("attributes", {}).get("label") == proposal.DOMAIN_LABEL)
    options = dropdown["attributes"]["options"]
    assert {proposal.domain_slug(o) for o in options} - {None} == set(DOMAINS)


# ---- commands -----------------------------------------------------------------

import commands  # noqa: E402


@pytest.mark.parametrize(
    "body,expected",
    [
        ("/validate", {"command": "validate", "args": ""}),
        ("thanks!\n/review again please", {"command": "review", "args": "again please"}),
        ("> /validate\nquoted only", None),
        ("```\n/validate\n```", None),
        ("run `/validate` when ready", None),
        ("/validated", None),
        ("/merge", None),
    ],
)
def test_find_command(body, expected):
    assert commands.find_command(body, ["validate", "attack", "review"]) == expected


# ---- validation_report --------------------------------------------------------

import validation_report  # noqa: E402

SPEC = {
    "metric": {"name": "success_rate", "direction": "higher"},
    "anchors": {"trivial": ["copy-last-frame", "random-actions"], "reference_model": "lewm", "min_gap": 0.15, "attack_tolerance": 0.05},
}
RECORDED = {"trivial": {"copy-last-frame": 0.06, "random-actions": 0.10}, "reference": {"model": "lewm", "score": 0.62}, "attacks": {}}


def _runs(**scores):
    return {k.replace("_", "-"): ({"score": v, "ci95": 0.03} if v is not None else {"error": "crashed"}) for k, v in scores.items()}


def test_validation_pass():
    runs = _runs(copy_last_frame=0.06, random_actions=0.11, reference=0.61, privileged_state=0.10)
    rep = validation_report.judge(SPEC, RECORDED, runs, ["privileged-state"])
    assert rep["verdict"] == "pass" and rep["best_trivial"] == 0.11
    assert rep["measured_results"]["attacks"] == {"privileged-state": 0.10}


def test_validation_fails_small_gap_attack_and_crash():
    runs = _runs(copy_last_frame=0.06, random_actions=None, reference=0.15, privileged_state=0.5)
    runs["privileged-state"]["attack_used_leak"] = True
    rep = validation_report.judge(SPEC, RECORDED, runs, ["privileged-state", "info-scan"])
    text = " ".join(rep["fails"])
    assert rep["verdict"] == "fail"
    assert "`random-actions` did not produce a score (crashed)" in text
    assert "less than min_gap" in text
    assert "attack `privileged-state`" in text and "privileged key" in text
    assert "`info-scan` did not produce a score (no result file)" in text


def test_validation_warns_on_stale_recorded_scores():
    runs = _runs(copy_last_frame=0.06, random_actions=0.10, reference=0.75)
    rep = validation_report.judge(SPEC, RECORDED, runs, [])
    assert rep["verdict"] == "warn" and "records 0.62" in rep["warns"][0]


def test_validation_lower_is_better():
    spec = {"metric": {"direction": "lower"}, "anchors": {"trivial": ["copy-last-frame"], "min_gap": 0.1, "attack_tolerance": 0.0}}
    rep = validation_report.judge(spec, {}, _runs(copy_last_frame=1.0, reference=0.5, constant_cost=0.95), ["constant-cost"])
    assert rep["verdict"] == "fail" and "attack `constant-cost`" in rep["fails"][0]


def test_validation_cli(task_copy, tmp_path):
    _, task = task_copy
    runs = tmp_path / "runs"
    runs.mkdir()
    for name, score in {"copy-last-frame": 0.06, "identity-latent": 0.08, "random-actions": 0.1, "reference": 0.62}.items():
        (runs / f"{name}.json").write_text(json.dumps({"score": score, "ci95": 0.03}))
    (runs / "info-scan.json").write_text("{broken")
    out, md = tmp_path / "r.json", tmp_path / "r.md"
    rc = validation_report.main(["--task", str(task), "--task-rel", "tasks/navigation/two-room-nav", "--runs", str(runs), "--attacks", "info-scan", "--sha", "abcdef1234567890", "--run-url", "https://x", "--out", str(out), "--markdown", str(md)])
    assert rc == 0
    rep = json.loads(out.read_text())
    assert rep["verdict"] == "fail" and "unreadable result" in rep["fails"][0]
    text = md.read_text()
    assert text.startswith(validation_report.MARKER) and "Validation ❌" in text and "`abcdef123456`" in text


def test_reassign():
    slots = _slots()
    out = reviewers.reassign(POOL, "domain", "navigation", {}, "a", slots)
    assert out["old"] == "nav1" and out["new"] == "nav2" and out["remove"] == ["domain review ✅"]
    out = reviewers.reassign(POOL, "technical", "navigation", {}, "a", slots, to="@tech2")
    assert out["slots"]["technical"] == "tech2" and out["request"] == ["tech2"]
    with pytest.raises(ValueError):
        reviewers.reassign(POOL, "technical", "navigation", {}, "a", slots, to="nav1")


# ---- discussion ---------------------------------------------------------------

import discussion  # noqa: E402


class FakeGraphQL:
    def __init__(self, labels=(), comments=()):
        self.labels = list(labels)
        self.comments = list(comments)
        self.mutations = []

    def __call__(self, query, variables):
        if "discussion(number" in query:
            return {"repository": {"id": "R", "discussion": {
                "id": "D1", "title": "[Task Proposal] x", "body": "b", "url": "u",
                "author": {"login": "alice"}, "category": {"name": "Task Proposals", "slug": "task-proposals"},
                "labels": {"nodes": [{"name": n} for n in self.labels]},
                "comments": {"nodes": self.comments},
            }}}
        if "label(name" in query:
            return {"repository": {"label": {"id": "L-" + variables["label"]}}}
        self.mutations.append((query.split("(")[1].split("{")[1].strip().split("(")[0], variables))
        return {}


def test_discussion_upsert_creates_then_updates_only_bot_comment():
    fake = FakeGraphQL(comments=[{"id": "C0", "body": "<!-- m --> forged", "author": {"login": "mallory"}}])
    assert discussion.upsert_comment("o/r", 1, "<!-- m -->", "hello", fake) == "created"
    op, vars_ = fake.mutations[-1]
    assert op == "addDiscussionComment" and "canary GUID" in vars_["body"]
    fake.comments.append({"id": "C1", "body": "<!-- m --> old", "author": {"login": "github-actions"}})
    assert discussion.upsert_comment("o/r", 1, "<!-- m -->", "new", fake) == "updated C1"
    assert fake.mutations[-1][0] == "updateDiscussionComment"


def test_discussion_labels_only_change_what_is_needed():
    fake = FakeGraphQL(labels=["proposal-declined ❌"])
    out = discussion.set_labels("o/r", 1, ["proposal-approved ✅"], ["proposal-declined ❌", "other"], fake)
    assert out == {"added": ["proposal-approved ✅"], "removed": ["proposal-declined ❌"]}
    assert [m[0] for m in fake.mutations] == ["addLabelsToLabelable", "removeLabelsFromLabelable"]
    assert fake.mutations[0][1]["labels"] == ["L-proposal-approved ✅"]


def test_every_label_the_automation_uses_is_defined():
    import yaml

    defined = {lab["name"] for lab in yaml.safe_load((ROOT / ".github" / "labels.yml").read_text())}
    used = set(reviewers.SLOT_LABEL.values()) | {reviewers.WAITING_AUTHOR, reviewers.WAITING_REVIEWER}
    used |= {proposal.APPROVED, proposal.DECLINED} | set(pr_overview.MANAGED) | {"validated ✅"}
    assert used <= defined, used - defined
    workflows = " ".join(p.read_text() for p in (ROOT / ".github" / "workflows").glob("*.yml"))
    for label in ("validated ✅", "waiting on reviewer", "new task", "task fix"):
        assert label in workflows
