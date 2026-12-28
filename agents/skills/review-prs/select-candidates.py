#!/usr/bin/env python3
"""Pick the detect candidates worth validating; write one validator prompt per PR.

Usage:
    python3 select-candidates.py --work-dir /var/tmp/review-prs/review-prs-XXXXX

Prints {"work_dir", "validators": [{"pr", "prompt_file", "results_file",
"candidates", "threads"}], "incomplete": [<pr>]} on stdout. A PR with no
candidates and none of the bot's earlier comments still open is clean and gets no
validator.
"""

import argparse
import importlib.util
import json
import os
import re
import sys
import tempfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(SCRIPT_DIR, filename)
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_post = _load("post_review", "post-review.py")
_prep = _load("prepare_review", "prepare-review.py")
# scripts/ is on sys.path once the two modules above have loaded.
import incremental_scope
import lib.knowledge_base as knowledge_base
import lib.rule_index as rule_index_lib

# Twice the posting cap, so the cap still has a choice after the validator drops some.
CANDIDATE_LIMIT = 2 * _post.MAX_COMMENTS_PER_PR

_CANDIDATE_FIELDS = (
    "file",
    "line",
    "severity",
    "rule",
    "rule_link",
    "issue",
    "draft_comment",
)


def log(msg):
    print(msg, file=sys.stderr)


def load_candidates(pr):
    """Every detect result for a PR. Returns (violations, missing, total)."""
    violations = []
    missing = 0
    prompts = pr.get("subagent_prompts", [])
    for entry in prompts:
        path = entry.get("results_file", "")
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            missing += 1
            log(
                f"WARNING: no detect results for PR #{pr['number']} "
                f"{entry.get('chunk_id', '?')}: {e}"
            )
            continue
        for v in data.get("violations", []) or []:
            if isinstance(v, dict) and v.get("file"):
                violations.append(v)
    return violations, missing, len(prompts)


_RULES_BY_DOC = {}


def rule_text(rule_link, bp_dir, kb_rules=None):
    """The text of the rule a link names, or None if it names none.

    A link is a knowledge base rule's URL when `kb_rules` has it, else an anchor
    in a best-practices doc."""
    if kb_rules and rule_link in kb_rules:
        return kb_rules[rule_link]["text"]
    m = re.search(r"/([^/]+\.md)#([A-Za-z0-9_-]+)$", rule_link or "")
    if not m:
        return None
    doc, anchor = m.groups()
    key = (bp_dir, doc)
    if key not in _RULES_BY_DOC:
        try:
            with open(os.path.join(bp_dir, doc)) as f:
                _RULES_BY_DOC[key] = _prep._cb_mod.split_into_rules(f.read())[1]
        except OSError:
            _RULES_BY_DOC[key] = []
    marker = re.compile(rf'<a id="{re.escape(anchor)}"')
    for rule in _RULES_BY_DOC[key]:
        if marker.search(rule["text"]):
            return rule["text"]
    return None


def select(pr, violations, existing_comments, bp_dir, reviewer_username=None):
    """The candidates post-review.py would still post, capped at CANDIDATE_LIMIT."""
    if "incremental_ranges" in pr:
        violations = [
            v
            for v in violations
            if incremental_scope.contains(pr["incremental_ranges"], v)
        ]
    violations = sorted(
        violations,
        key=lambda v: _post.SEVERITY_ORDER.get(v.get("severity", "low"), 2),
    )
    violations = _post.filter_violations_by_rule_link(violations)
    kb_rules = knowledge_base.load(pr.get("knowledge_base_file"))
    known = []
    for v in violations:
        if v.get("rule_link") and rule_text(v["rule_link"], bp_dir, kb_rules) is None:
            log(
                f"DROPPED: {v.get('file')}:{v.get('line')} cites "
                f"{v['rule_link']}, which names no rule"
            )
            continue
        known.append(v)
    violations = _post.deduplicate_batch_violations(known)
    violations = _post.deduplicate_violations(
        violations, existing_comments, reviewer_username
    )
    # Nits are not weighed against the higher-severity candidates yet: the
    # validator may drop those, and post-review.py weighs what it keeps.
    kept, _ = _post.prioritize_violations(
        violations, limit=CANDIDATE_LIMIT, nit_threshold=None
    )
    return kept


def validator_diff(diff_file, files):
    """The reviewed diff of just the files the candidates are on."""
    try:
        with open(diff_file) as f:
            sections = _prep.split_diff(f.read())
    except OSError:
        return "", {}
    shown = [
        s
        for path, s in sections.items()
        if path in files and not _prep.omitted_reason(path, s)
    ]
    text = _prep.join_sections(shown)
    return text, _prep.parse_diff_line_ranges(text)


def load_open_threads(pr):
    """The bot's unresolved threads as the validator sees them: a short id and
    the comment, without GitHub's node id."""
    try:
        with open(pr.get("open_threads_file") or "") as f:
            threads = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    return [
        {
            "id": f"t{i}",
            "file": t.get("path", ""),
            "line": t.get("line"),
            "comment": t.get("body", ""),
        }
        for i, t in enumerate(threads, 1)
    ]


def rule_index(pr, bp_dir):
    """The rules this PR was checked against: the docs its detect passes read."""
    docs = [
        p["doc"]
        for p in pr.get("subagent_prompts", [])
        if p.get("kind") == "rules" and p.get("doc") and p["doc"] != knowledge_base.DOC
    ]
    return rule_index_lib.index_for(bp_dir, docs, _prep.BP_LINK_BASE)


def docs_dir_in_repo(bp_dir):
    """Where the rule docs sit inside the repo, or "" when they sit outside it."""
    rel = os.path.relpath(bp_dir, _prep.TARGET_REPO_PATH)
    return "" if rel.startswith("..") else rel


def write_validator(pr, candidates, reviewer_username, bp_dir, threads=()):
    pr_work_dir = os.path.dirname(pr["file_hashes_file"])
    numbered = []
    for i, v in enumerate(candidates, 1):
        entry = {"id": f"c{i}"}
        entry.update({k: v[k] for k in _CANDIDATE_FIELDS if k in v})
        numbered.append(entry)
    kb_rules = knowledge_base.load(pr.get("knowledge_base_file"))
    cited = []
    for link in dict.fromkeys(v["rule_link"] for v in candidates if v.get("rule_link")):
        cited.append((link, rule_text(link, bp_dir, kb_rules)))
    diff_text, ranges = validator_diff(
        pr.get("diff_file", ""), {v["file"] for v in candidates}
    )
    prior = ""
    try:
        with open(pr.get("prior_comments_file", "")) as f:
            prior = f.read()
    except OSError:
        pass
    ctx = {
        "number": pr["number"],
        "title": pr.get("title", ""),
        "base_ref": pr.get("baseRefName", ""),
        "has_approval": pr.get("hasApproval", False),
        "prior_comments": prior,
        "reviewer_username": reviewer_username,
        "guidance": _prep.REVIEW_GUIDANCE,
        "rereview_note": (
            "Only new findings are limited to the tip-to-tip diff. Check all earlier "
            "review comments against the current source, wherever they are."
            if "incremental_ranges" in pr
            else None
        ),
        "link_rules": _prep.REVIEW_LINK_RULES,
        "propose": _prep.REVIEW_PROPOSE_PRACTICES,
    }
    if _prep.REVIEW_LINK_RULES or _prep.REVIEW_PROPOSE_PRACTICES:
        ctx["rule_index"] = rule_index(pr, bp_dir)
        ctx["docs_dir"] = docs_dir_in_repo(bp_dir)
    prompt_file = os.path.join(pr_work_dir, "validate_prompt.txt")
    results_file = os.path.join(pr_work_dir, "validated.json")
    prompt = _prep.build_validate_prompt(
        ctx,
        numbered,
        cited,
        diff_text,
        ranges,
        pr.get("images", []),
        pr.get("source_path") or pr.get("worktree_path") or _prep.TARGET_REPO_PATH,
        results_file,
        threads,
    )
    with open(prompt_file, "w") as f:
        f.write(prompt)
    return {
        "prompt_file": prompt_file,
        "results_file": results_file,
        "candidates": len(numbered),
        "threads": len(threads),
        "prompt_chars": len(prompt),
    }


def write_manifest(path, manifest):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".manifest-")
    with os.fdopen(fd, "w") as f:
        json.dump(manifest, f, indent=2)
    os.replace(tmp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--work-dir", required=True)
    args = parser.parse_args()

    manifest_path = os.path.join(args.work_dir, "manifest.json")
    with open(manifest_path) as f:
        manifest = json.load(f)
    repo = manifest["pr_repo"]
    reviewer_username = manifest["reviewer_username"]

    validators = []
    incomplete = []
    for pr in manifest.get("prs", []):
        number = pr["number"]
        if pr.get("patch_unchanged"):
            # prepare-review.py found the patch what it was at the last review:
            # no detector ran and no validator is written, so open threads are
            # answered from the host's state alone.
            log(f"PR #{number}: patch unchanged since the last review; no validator")
            pr["detected"] = 0
            pr["validation"] = None
            continue
        violations, missing, total = load_candidates(pr)
        if total and missing == total:
            log(f"PR #{number}: no detect results at all; not reviewed")
            pr["review_incomplete"] = True
            pr["validation"] = None
            incomplete.append(number)
            continue
        existing = _post.fetch_existing_comments(repo, number) if violations else []
        candidates = select(pr, violations, existing, _prep.BP_DIR, reviewer_username)
        pr["detected"] = len(violations)
        log(f"PR #{number}: {len(violations)} detected, {len(candidates)} to validate")
        threads = load_open_threads(pr)
        if not candidates and not threads:
            pr["validation"] = None
            continue
        pr["validation"] = write_validator(
            pr, candidates, reviewer_username, _prep.BP_DIR, threads
        )
        validators.append({"pr": number, **pr["validation"]})

    write_manifest(manifest_path, manifest)
    print(
        json.dumps(
            {
                "work_dir": args.work_dir,
                "validators": validators,
                "incomplete": incomplete,
            }
        )
    )


if __name__ == "__main__":
    main()
