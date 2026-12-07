"""Restrict a descendant re-review to provable, commentable tip-to-tip edits."""

import re
import subprocess

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def _added_lines(section):
    """Right-side additions, keyed by absolute line (not context or file headers)."""
    added = {}
    pos = None
    for line in section.split("\n"):
        hunk = _HUNK.match(line)
        if hunk:
            pos = int(hunk[1])
        elif pos is not None and line.startswith(("+", " ")):
            if line.startswith("+"):
                added[pos] = line[1:]
            pos += 1
    return added


def _anchor_deletions(section, additions):
    """Give a -U0 deletion its immediate context, only on a current PR addition."""
    header, *chunks = section.split("\n@@ ")
    for i, chunk in enumerate(chunks):
        line, _, body = chunk.partition("\n")
        match = re.fullmatch(r"-(\d+)(?:,(\d+))? \+(\d+),0 @@(.*)", line)
        if not match:
            continue
        start, count, before = int(match[1]), int(match[2] or 1), int(match[3])
        if before in additions:
            start -= 1
            anchor = before
            body = " " + additions[anchor] + "\n" + body
        elif before + 1 in additions:
            anchor = before + 1
            body = body.rstrip("\n") + "\n " + additions[anchor] + "\n"
        else:
            return None
        chunks[i] = f"-{start},{count + 1} +{anchor},1 @@{match[4]}\n{body}"
    return "\n@@ ".join([header, *chunks])


def scoped_sections(
    repo, old, head, current, changed, split_diff, prior_hashes=None, section_hash=None
):
    """Return the tip diff for hash-changed files, or None for a broader review.

    Only use plain text hunks whose entire new side is present as additions
    at those coordinates in the current PR patch. A deletion with no adjacent
    PR-added line, a rename/mode change, or a file with no matching tip diff is
    not evidence of a clean review: keep the full review in those cases.
    """
    if not all(isinstance(s, str) and _OID.fullmatch(s) for s in (old, head)):
        return None
    git = ["git", "-C", repo, "--literal-pathspecs"]
    diff = [
        *git,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--src-prefix=a/",
        "--dst-prefix=b/",
    ]
    try:
        base = (
            subprocess.check_output(
                [*git, "merge-base", old, head], stderr=subprocess.PIPE, timeout=30
            )
            .decode("ascii")
            .strip()
        )
        if base != old:
            # After a rebase the old tip isn't an ancestor. Only compare the two
            # tips if their common base reproduces BOTH known PR patches for
            # every selected file; base-branch changes are not author feedback.
            if not prior_hashes or not section_hash or not _OID.fullmatch(base):
                return None
            for tip, expected in (
                (old, prior_hashes),
                (head, {p: section_hash(current[p]) for p in changed}),
            ):
                patch = subprocess.check_output(
                    [*diff, base, tip, "--", *changed],
                    stderr=subprocess.PIPE,
                    timeout=60,
                ).decode("utf-8")
                sections = split_diff(patch)
                if any(
                    p not in sections or section_hash(sections[p]) != expected.get(p)
                    for p in changed
                ):
                    return None
        patch = subprocess.run(
            [
                *diff,
                "--unified=0",
                "--inter-hunk-context=0",
                old,
                head,
                "--",
                *changed,
            ],
            check=True,
            capture_output=True,
            timeout=60,
        ).stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None

    delta = split_diff(patch)
    result = {}
    for path in changed:
        section = delta.get(path, "")
        header, sep, _ = section.partition("\n@@ ")
        headers = header.split("\n")
        if (
            not sep
            or headers[-1] != f"+++ b/{path}"
            or any(
                line.startswith(("old mode", "new mode", "rename ", "copy "))
                for line in headers
            )
        ):
            return None
        additions = _added_lines(current[path])
        tip_lines = _added_lines(section)
        if any(additions.get(n) != s for n, s in tip_lines.items()):
            return None
        anchored = _anchor_deletions(section, additions)
        if anchored is None:
            return None
        result[path] = anchored
    return result or None


def contains(ranges, finding):
    """A new finding must already be anchored; do not move it into scope."""
    line = finding.get("line")
    path = finding.get("file")
    return (
        isinstance(path, str)
        and type(line) is int
        and any(start <= line <= end for start, end in ranges.get(path, ()))
    )
