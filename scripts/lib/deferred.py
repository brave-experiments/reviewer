"""Findings a review validated but did not post, kept in the review cache.

A review leaves out the nits when higher-severity comments crowd them, and a
follow-up review only reads what changed since, so a nit left out would never
be said. The cache keeps it under `_deferred`, per PR, with the hash of its
file's patch from when it was left out, and a later review posts it once no
blocking comment is open and its file has not changed.

    key = finding_key(finding)
    usable = still_valid(entry["findings"], current_hashes)
"""

# The most findings kept for one PR, and the most PRs kept: the oldest PR goes first.
MAX_FINDINGS_PER_PR = 50
MAX_PRS = 200


def finding_key(finding):
    """What makes two findings the same one: where it is and which rule it cites."""
    return f"{finding['file']}:{finding.get('line')}:{finding.get('rule_link') or finding.get('rule')}"


def still_valid(findings, file_hashes):
    """The findings whose file's patch is the one they were found in."""
    return [
        f
        for f in findings
        if file_hashes.get(f["file"]) is not None
        and f.get("file_hash") == file_hashes[f["file"]]
    ]
