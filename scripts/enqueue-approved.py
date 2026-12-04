#!/usr/bin/env python3
"""
Queue a PR for merge once every reviewer account of this checkout has approved it.

Runs after a bot approves. It reads GitHub and decides with fixed rules, so it
costs no model tokens and gives the same answer every time. The review session
never runs it: post-review.py and prepare-review.py do, outside the session, as
the reviewer account.

Only a project whose profile sets `review.enqueueWhenApproved` is queued.

The PR is queued when all of these hold:

- it is open, not a draft, and not already queued
- it does not carry the `human-review-required` label
- GitHub reports it mergeable and no check has failed (a check still running
  is left to GitHub: `gh pr merge` turns on auto-merge until required checks pass)
- every reviewer account configured here for this repository (config.json and
  each config.<name>.json) has an approval as its latest review, on the
  current head commit
- nobody's latest review requests changes
- no review thread is unresolved

The merge is requested with `gh pr merge` and no merge strategy, pinned to the
head commit that was read, so a push after the read is not queued unreviewed.
On a branch with a merge queue that adds the PR to the queue; the queue and its
required checks decide the merge.

Usage:
    python3 enqueue-approved.py <pr-number> [--repo owner/name] [--dry-run]

Prints one JSON object. Exit 0 when the PR was queued (or would be, with
--dry-run), 1 when it was not, with the reason.
"""

import argparse
import glob
import json
import os
import subprocess
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_DIR)
from lib.load_config import (
    bot_dir,
    get_config,
    load_config,
    load_profile,
    require_config,
    review_enqueue_when_approved,
)

# A PR carrying this label needs a person to look at it before it merges.
HUMAN_REVIEW_LABEL = "human-review-required"
FAILED_CHECKS = ("FAILURE", "ERROR")

QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      state
      isDraft
      mergeable
      headRefOid
      isInMergeQueue
      autoMergeRequest { enabledAt }
      labels(first: 100) { pageInfo { hasNextPage } nodes { name } }
      latestReviews(first: 100) {
        nodes { state author { login } commit { oid } }
      }
      reviewThreads(first: 100) {
        pageInfo { hasNextPage }
        nodes { isResolved }
      }
      commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
    }
  }
}
"""


class GhFailed(Exception):
    pass


def run_gh(arguments):
    """One `gh` command, its standard output."""
    try:
        done = subprocess.run(
            ["gh", *arguments],
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GhFailed(f"gh could not be run: {error}") from None
    if done.returncode != 0:
        raise GhFailed(f"gh exited {done.returncode}: {done.stderr.strip()}")
    return done.stdout


def bot_accounts(repo, base_dir=None):
    """The reviewer accounts this checkout runs for `repo`, lowercased.

    One per config file: config.json and each config.<name>.json whose
    project.prRepository is `repo`. A file that does not parse is skipped.
    """
    base = base_dir or bot_dir()
    accounts = set()
    for path in sorted(glob.glob(os.path.join(base, "config*.json"))):
        if os.path.basename(path) == "config.example.json":
            continue
        try:
            with open(path) as f:
                config = json.load(f)
        except (OSError, ValueError):
            continue
        if get_config(config, "project.prRepository") != repo:
            continue
        username = get_config(config, "reviewer.username")
        if isinstance(username, str) and username.strip():
            accounts.add(username.strip().lower())
    return sorted(accounts)


def fetch_pr(repo, number, gh=run_gh):
    """The pull request as the GraphQL query returns it."""
    owner, _, name = repo.partition("/")
    output = gh(
        [
            "api",
            "graphql",
            "-f",
            f"query={QUERY}",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
            "-F",
            f"number={number}",
        ]
    )
    try:
        pr = json.loads(output)["data"]["repository"]["pullRequest"]
    except (ValueError, KeyError, TypeError):
        raise GhFailed("gh did not print the pull request") from None
    if not isinstance(pr, dict):
        raise GhFailed("the pull request was not found")
    return pr


def _nodes(connection):
    nodes = (connection or {}).get("nodes")
    return nodes if isinstance(nodes, list) else []


def decide(pr, accounts):
    """(True, "") when the PR may be queued, else (False, the reason)."""
    if pr.get("state") != "OPEN":
        return False, f"the pull request is {str(pr.get('state')).lower()}, not open"
    if pr.get("isDraft") is not False:
        return False, "the pull request is a draft"
    if pr.get("isInMergeQueue") or pr.get("autoMergeRequest"):
        return False, "the pull request is already queued to merge"

    labels = pr.get("labels") or {}
    if (labels.get("pageInfo") or {}).get("hasNextPage"):
        return False, "the pull request has more labels than were read"
    if any(
        (label.get("name") or "").lower() == HUMAN_REVIEW_LABEL
        for label in _nodes(labels)
    ):
        return False, f"the pull request is labelled {HUMAN_REVIEW_LABEL}"

    if pr.get("mergeable") != "MERGEABLE":
        return False, f"GitHub reports it as {pr.get('mergeable')}, not MERGEABLE"
    commits = _nodes(pr.get("commits"))
    rollup = (
        ((commits[0].get("commit") or {}).get("statusCheckRollup") or {})
        if commits
        else {}
    )
    # A check still running is not a reason to wait here: the sweep does not
    # review an approved PR again, so nothing would come back to queue it.
    # `gh pr merge` without a strategy turns on auto-merge when required checks
    # have not passed, and GitHub waits for them. A failed check is refused.
    if rollup.get("state") in FAILED_CHECKS:
        return False, f"checks are {rollup['state']}"

    if not accounts:
        return False, "no reviewer account is configured for this repository"
    latest = {}
    for review in _nodes(pr.get("latestReviews")):
        login = ((review.get("author") or {}).get("login") or "").lower()
        if login:
            latest[login] = review
    if any(r.get("state") == "CHANGES_REQUESTED" for r in latest.values()):
        return False, "a review requests changes"
    head = pr.get("headRefOid")
    for account in accounts:
        review = latest.get(account)
        if not review or review.get("state") != "APPROVED":
            return False, f"{account} has not approved"
        if (review.get("commit") or {}).get("oid") != head:
            return False, f"{account}'s approval is not of the head commit"

    threads = pr.get("reviewThreads") or {}
    if (threads.get("pageInfo") or {}).get("hasNextPage"):
        return False, "the pull request has more review threads than were read"
    unresolved = sum(1 for t in _nodes(threads) if t.get("isResolved") is not True)
    if unresolved:
        return False, f"{unresolved} review thread(s) are unresolved"
    return True, ""


def enqueue(repo, number, head, gh=run_gh):
    """Ask for the merge, pinned to `head`."""
    gh(["pr", "merge", str(number), "--repo", repo, "--match-head-commit", head])


def process(repo, number, accounts, dry_run=False, gh=run_gh):
    """Returns (queued, reason)."""
    try:
        pr = fetch_pr(repo, number, gh)
        ok, reason = decide(pr, accounts)
        if not ok:
            return False, reason
        if dry_run:
            return True, "would be queued"
        enqueue(repo, number, pr["headRefOid"], gh)
    except GhFailed as error:
        return False, str(error)
    return True, "queued"


def main():
    config = load_config()
    parser = argparse.ArgumentParser(
        description="Queue a PR for merge once every reviewer account approved it"
    )
    parser.add_argument("pr_number", type=int)
    parser.add_argument(
        "--repo", default=require_config(config, "project.prRepository")
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not review_enqueue_when_approved(load_profile(config)):
        queued, reason = False, "queueing is not enabled for this project"
    else:
        queued, reason = process(
            args.repo, args.pr_number, bot_accounts(args.repo), args.dry_run
        )
    print(json.dumps({"queued": queued, "reason": reason}))
    sys.exit(0 if queued else 1)


if __name__ == "__main__":
    main()
