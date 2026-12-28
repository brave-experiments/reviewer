#!/usr/bin/env python3
"""Update the review-prs cache with a PR's HEAD SHA after review.

Also updates _last_run timestamp so the next fetch-prs.py run uses it
as the cutoff instead of a fixed N-day window. This prevents gaps if a
cron run is missed.

Usage:
  update-cache.py <pr_number> <head_ref_oid>            # Update SHA only
  update-cache.py <pr_number> <head_ref_oid> --approve   # Update SHA + mark approved
  update-cache.py <pr_number> <head_ref_oid> --file-hashes=<path>   # + per-file hashes
  update-cache.py <pr_number> <head_ref_oid> --deferred=<path>      # + findings left unposted

With --approve and --file-hashes the hashes are also kept as `_approved_files`:
the patch the bot approved. An approval without hashes clears that record.

`--deferred` names a JSON file `{"add": [finding, ...], "remove": [key, ...]}`:
the findings a review validated but left out, kept in `_deferred` for a later
review to post (see lib/deferred.py), and the keys of those it has posted since.
Stored findings whose file's patch has changed since are dropped.
"""

import json
import os
import sys
from datetime import datetime, timezone

_script_dir = os.path.dirname(os.path.abspath(__file__))
_bot_dir = os.path.join(_script_dir, "..", "..", "..")
sys.path.insert(0, os.path.join(_bot_dir, "scripts"))
from lib.deferred import MAX_FINDINGS_PER_PR, MAX_PRS, finding_key, still_valid
from lib.file_lock import locked_json_update
from lib.load_config import load_config, require_config, state_path

args = [a for a in sys.argv[1:] if not a.startswith("--")]
flags = [a for a in sys.argv[1:] if a.startswith("--")]

if len(args) != 2:
    print(
        f"Usage: {sys.argv[0]} <pr_number> <head_ref_oid> [--approve] "
        "[--file-hashes=<path>]",
        file=sys.stderr,
    )
    sys.exit(1)

pr_number = args[0]
head_ref_oid = args[1]
approve = "--approve" in flags
file_hashes = None
deferred = None
for flag in flags:
    if flag.startswith("--file-hashes="):
        with open(flag.split("=", 1)[1]) as f:
            file_hashes = json.load(f)
    elif flag.startswith("--deferred="):
        with open(flag.split("=", 1)[1]) as f:
            deferred = json.load(f)

# Oldest entries go first: a PR that stops moving stops being reviewed.
MAX_FILE_HASH_ENTRIES = 500

# Absolute, not relative to the caller's cwd: the cache is one file per bot
# directory, and two runs that disagreed about where it lives would each keep
# half the entries.
cache_path = os.path.normpath(state_path("review-prs-cache.json", base_dir=_bot_dir))

# Read, mutate and write under one lock. Review sessions overlap — the
# review-request poll runs every five minutes and does not wait for the
# previous one — so two of them finish moments apart, and an unlocked
# read-modify-write drops whichever entry was written first. The write is
# atomic for the same reason: a torn file parses as no cache at all, which
# sends the next fetch-prs.py back to its fixed N-day window.
with locked_json_update(cache_path) as cache:
    cache[pr_number] = head_ref_oid
    cache["_last_run"] = datetime.now(timezone.utc).isoformat()

    if approve:
        approved = set(cache.get("_approved", []))
        approved.add(pr_number)
        cache["_approved"] = sorted(approved)
        approved_files = cache.get("_approved_files", {})
        approved_files.pop(pr_number, None)
        if file_hashes is not None:
            approved_files[pr_number] = file_hashes
        while len(approved_files) > MAX_FILE_HASH_ENTRIES:
            approved_files.pop(next(iter(approved_files)))
        cache["_approved_files"] = approved_files

    if file_hashes is not None:
        files = cache.get("_files", {})
        files.pop(pr_number, None)
        files[pr_number] = file_hashes
        while len(files) > MAX_FILE_HASH_ENTRIES:
            files.pop(next(iter(files)))
        cache["_files"] = files

    if deferred is not None:
        stored = cache.get("_deferred", {})
        entry = stored.pop(pr_number, {"findings": []})
        hashes = (
            file_hashes
            if file_hashes is not None
            else cache.get("_files", {}).get(pr_number, {})
        )
        gone = set(deferred.get("remove", []))
        kept = {
            finding_key(f): f
            for f in still_valid(entry["findings"], hashes)
            if finding_key(f) not in gone
        }
        for f in deferred.get("add", []):
            kept[finding_key(f)] = dict(f, file_hash=hashes.get(f["file"]))
        findings = list(kept.values())[-MAX_FINDINGS_PER_PR:]
        if findings:
            stored[pr_number] = {"head": head_ref_oid, "findings": findings}
        while len(stored) > MAX_PRS:
            stored.pop(next(iter(stored)))
        cache["_deferred"] = stored

_config = load_config()
_pr_repo = require_config(_config, "project.prRepository")

status = "approved + cached" if approve else "cached"
print(
    f"Cache updated ({status}): [PR #{pr_number}](https://github.com/{_pr_repo}/pull/{pr_number}) -> {head_ref_oid}"
)
