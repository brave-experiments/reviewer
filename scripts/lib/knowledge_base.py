"""The review rules of a Brave checkout's knowledge bases, for the detect passes.

A brave-core checkout that has `docs/knowledge_base` also has the matcher that
says which of its rules, and of Chromium's `agents/knowledge_base`, a change
needs (`tools/cr/codehealth/scripts/knowledge_base.py match`). Each rule is a
file of its own, read online at a URL, instead of an anchor in a best-practices
document, so the rules a PR matches are handed to the detect passes in chunks
of their own and cited by that URL.

The matcher runs in the target checkout, on the PR's diff and its head commit,
so the rules are those of the checkout, never ones the PR itself adds, and
Chromium's sit above it in `src`.

    rules = match(diff_text, head_sha, target_repo, changed)
    chunks = chunk(rules)
    save(rules, path)
"""

import json
import os
import shutil
import subprocess

MATCHER = os.path.join("tools", "cr", "codehealth", "scripts", "knowledge_base.py")
BRAVE_RULES = os.path.join("docs", "knowledge_base", "rules")
# The doc name its chunks carry in the manifest.
DOC = "knowledge-base"
# Rules per detect prompt, and the most text one may carry: a rule file is a
# paragraph or two with examples, much more than a best-practices section.
CHUNK_RULES = 8
CHUNK_CHARS = 60_000
MATCH_TIMEOUT_S = 600
# Where a checkout of Chromium's `src` keeps depot_tools, relative to the
# brave-core checkout inside it.
_DEPOT_TOOLS = (
    os.path.join(os.pardir, "vendor", "depot_tools"),
    os.path.join(os.pardir, "third_party", "depot_tools"),
)


def present(target_repo):
    """True when the checkout has knowledge base rules and the matcher for them."""
    return bool(target_repo) and (
        os.path.isfile(os.path.join(target_repo, MATCHER))
        and os.path.isdir(os.path.join(target_repo, BRAVE_RULES))
    )


def _vpython(target_repo):
    """The vpython3 that runs the matcher: the one on PATH, else the checkout's depot_tools."""
    found = shutil.which("vpython3")
    if found:
        return found
    for tools in _DEPOT_TOOLS:
        path = os.path.normpath(os.path.join(target_repo, tools, "vpython3"))
        if os.path.isfile(path):
            return path
    return None


def match(diff_text, head_sha, target_repo, changed, log=lambda msg: None):
    """The knowledge base rules a PR's diff needs, most severe first.

    Each is the matcher's entry for it plus `text`, the rule file, and `files`
    cut down to the paths in `changed`. A rule whose matching lines are all in
    files outside `changed` is left out. Rules for a whole language that match
    on a file's path alone are left out too: they number in the hundreds for one
    C++ change, and most are about other code.

    Returns [] when the checkout has no knowledge base, and logs why when the
    matcher cannot run.
    """
    if not present(target_repo):
        return []
    vpython = _vpython(target_repo)
    if not vpython:
        log("  WARNING: knowledge base skipped: vpython3 not found")
        return []
    try:
        result = subprocess.run(
            [vpython, MATCHER, "match", "-", "--head", head_sha],
            input=diff_text,
            cwd=target_repo,
            capture_output=True,
            text=True,
            timeout=MATCH_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        log(f"  WARNING: knowledge base skipped: {e}")
        return []
    if result.returncode != 0:
        log(f"  WARNING: knowledge base skipped: {result.stderr.strip()[-500:]}")
        return []
    try:
        matches = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        log(f"  WARNING: knowledge base skipped: unreadable matcher output: {e}")
        return []

    keep = set(changed)
    rules = []
    for m in matches:
        if m["name"].startswith("general/") and not m["targeted"]:
            continue
        files = {p: lines for p, lines in m["files"].items() if p in keep}
        if m["files"] and not files:
            continue
        try:
            with open(m["file"], encoding="utf-8") as f:
                text = f.read()
        except OSError as e:
            log(f"  WARNING: knowledge base rule {m['name']} unreadable: {e}")
            continue
        rules.append(dict(m, files=files, text=text))
    return rules


def _entry(rule):
    where = ", ".join(
        f"{path} ({len(lines)} line{'s' if len(lines) != 1 else ''})"
        for path, lines in rule["files"].items()
    )
    scope = "the lines it is about" if rule["targeted"] else "the files"
    return "\n".join(
        [
            f"### {rule['name']}",
            f"Severity: {rule['severity']}. URL: {rule['url']}",
            f"Matched on {scope}: {where or 'the change as a whole'}",
            "",
            rule["text"].strip("\n"),
            "",
        ]
    )


def chunk(rules):
    """Chunks of rules, one detect prompt each, in the shape chunk-best-practices.py gives."""
    groups = []
    current, size = [], 0
    for rule in rules:
        length = len(rule["text"])
        if current and (len(current) >= CHUNK_RULES or size + length > CHUNK_CHARS):
            groups.append(current)
            current, size = [], 0
        current.append(rule)
        size += length
    if current:
        groups.append(current)
    return [
        {
            "doc": DOC,
            "chunk_index": i,
            "total_chunks": len(groups),
            "rule_count": len(group),
            "headings": [r["name"] for r in group],
            "content": "\n".join(_entry(r) for r in group),
            "knowledge_base": True,
            "files": sorted({p for r in group for p in r["files"]}),
            "whole_change": any(not r["files"] for r in group),
        }
        for i, group in enumerate(groups)
    ]


def save(rules, path):
    """Write the matched rules, by URL, for the passes after detect to read."""
    with open(path, "w") as f:
        json.dump(
            {
                r["url"]: {
                    "name": r["name"],
                    "summary": r["summary"],
                    "text": r["text"],
                }
                for r in rules
            },
            f,
            indent=1,
        )


def load(path):
    """The rules `save` wrote, by URL; {} when there are none."""
    try:
        with open(path or "") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
