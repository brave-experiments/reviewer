#!/usr/bin/env python3
"""Request a review from the reviewer account on the pull requests that need one.

This is what the `pull_request_target` workflow in the PR repository used to do,
moved to a schedule so the repository needs no privileged trigger. It asks GitHub
one GraphQL question per page of open PRs and makes one REST call per PR it
requests. No model is involved, so a run that finds nothing, and one that finds
something, costs no tokens.

A PR gets a request when all of these hold:

  * its author is a registered org member (lib/org_gate.py, the same gate every
    review job uses) and is not the reviewer account itself;
  * it is not a draft;
  * the reviewer is not already a requested reviewer; and
  * one of:
      - the reviewer has never reviewed it (a new PR, or a draft that was marked
        ready for review);
      - the head commit is not the one the reviewer's last review was made on
        (new commits since), unless the profile sets
        "requestReviewsOnNewCommits": false (--no-new-commits), as brave-core
        does: the sweep still reviews a push, but nothing is requested for it,
        so the review is not mistaken for a person asking about their fix; or
      - it was marked ready for review after the reviewer's last review (a draft
        that comes back), unless that review was an approval of the current head:
        nothing changed since the approval, so asking again would only repeat it.
        A change request, comment or dismissed review on the same head is asked
        again, since marking ready after one is plausibly a request for another look.

GitHub drops the reviewer from the requested reviewers the moment it submits a
review, so the queue is GitHub's, not a file here: a PR that was answered stays
quiet until it changes again. The requests this makes are what
lib/review-requests.sh turns into reviews.

Only PRs updated within the last --max-age-days days are looked at, and at most
--max-requests are made per run (the rest wait for the next one), so a machine
that was off for a week does not wake up and request a hundred reviews at once.

    python3 request_reviews.py --repo OWNER/NAME --reviewer LOGIN [--no-new-commits] [--dry-run]

Exit codes: 0 done (including "nothing to do"), 1 a query or a request failed or
the members file cannot be read. Nothing is requested on a failed query.
"""

import argparse
import json
import os
import subprocess  # nosemgrep
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))

from lib import org_gate  # noqa: E402

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
PAGE_SIZE = 50
MAX_PAGES = 10
DEFAULT_MAX_AGE_DAYS = 3
DEFAULT_MAX_REQUESTS = 10

QUERY = (
    """
query($owner: String!, $name: String!, $reviewer: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: %d, after: $cursor,
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        isDraft
        updatedAt
        headRefOid
        author { login }
        reviewRequests(first: 50) {
          nodes { requestedReviewer { __typename ... on User { login } } }
        }
        reviews(author: $reviewer, last: 1,
                states: [APPROVED, CHANGES_REQUESTED, COMMENTED, DISMISSED]) {
          nodes { state submittedAt commit { oid } }
        }
        timelineItems(itemTypes: [READY_FOR_REVIEW_EVENT], last: 1) {
          nodes { ... on ReadyForReviewEvent { createdAt } }
        }
      }
    }
  }
}
"""
    % PAGE_SIZE
)


class RequestError(RuntimeError):
    """GitHub could not be asked, or refused. Nothing is assumed about the PR."""


class GitHub:
    """The one read and the one write this module makes, through gh as whoever
    runs it. Tests replace it."""

    @staticmethod
    def _gh(*args):
        result = subprocess.run(  # nosemgrep
            ["gh", *args], capture_output=True, text=True, timeout=120
        )
        if result.returncode != 0:
            raise RequestError(f"gh {' '.join(args[:2])}: {result.stderr.strip()}")
        return result.stdout

    def pages(self, repo, reviewer):
        """Pages of open PRs, most recently updated first."""
        owner, _, name = repo.partition("/")
        cursor = None
        for _ in range(MAX_PAGES):
            args = [
                "api", "graphql",
                "-f", f"query={QUERY}",
                "-f", f"owner={owner}", "-f", f"name={name}",
                "-f", f"reviewer={reviewer}",
            ]  # fmt: skip
            if cursor:
                args += ["-f", f"cursor={cursor}"]
            data = json.loads(self._gh(*args))
            if data.get("errors"):
                raise RequestError(f"graphql: {data['errors'][0].get('message')}")
            try:
                page = data["data"]["repository"]["pullRequests"]
            except (KeyError, TypeError):
                raise RequestError("graphql: no pull requests in the answer") from None
            yield page["nodes"]
            if not page["pageInfo"]["hasNextPage"]:
                return
            cursor = page["pageInfo"]["endCursor"]

    def request_review(self, repo, number, reviewer):
        self._gh(
            "api", "--method", "POST", f"repos/{repo}/pulls/{number}/requested_reviewers",
            "-f", f"reviewers[]={reviewer}",
        )  # fmt: skip


def _nodes(value):
    nodes = (value or {}).get("nodes") if isinstance(value, dict) else None
    return [n for n in nodes or [] if isinstance(n, dict)]


def decide(pr, reviewer, members, new_commits=True):
    """Why this PR needs a review request, or None when it does not.

    `new_commits` False leaves a PR that was reviewed before alone when it only
    has new commits."""
    author = (pr.get("author") or {}).get("login") or ""
    if not author or author.lower() == reviewer.lower():
        return None
    if not org_gate.is_member(author, members):
        return None
    if pr.get("isDraft"):
        return None
    for node in _nodes(pr.get("reviewRequests")):
        asked = node.get("requestedReviewer") or {}
        if (asked.get("login") or "").lower() == reviewer.lower():
            return None

    ready = max(
        (n.get("createdAt") or "" for n in _nodes(pr.get("timelineItems"))), default=""
    )
    reviews = _nodes(pr.get("reviews"))
    if not reviews:
        return "marked ready for review" if ready else "new pull request"
    last = reviews[-1]
    if new_commits and (last.get("commit") or {}).get("oid") != pr.get("headRefOid"):
        return "new commits since the last review"
    if last.get("state") == "APPROVED" and (last.get("commit") or {}).get(
        "oid"
    ) == pr.get("headRefOid"):
        return None
    # ISO 8601 UTC timestamps compare correctly as strings.
    if ready and ready > (last.get("submittedAt") or ""):
        return "marked ready for review again"
    return None


def needing_review(gh, repo, reviewer, members, now, max_age_days, new_commits=True):
    """[(number, reason)] for the open PRs that need a request, newest update first."""
    cutoff = (now - timedelta(days=max_age_days)).strftime(TIME_FORMAT)
    found = []
    for page in gh.pages(repo, reviewer):
        for pr in page:
            # Pages come most recently updated first: the rest are older still.
            if (pr.get("updatedAt") or "") < cutoff:
                return found
            reason = decide(pr, reviewer, members, new_commits)
            if reason:
                found.append((pr["number"], reason))
    return found


def run(
    gh, repo, reviewer, members, now, max_age_days, max_requests, dry_run, out,
    new_commits=True,
):  # fmt: skip
    """Make the requests. Returns the number that failed."""
    found = needing_review(gh, repo, reviewer, members, now, max_age_days, new_commits)
    failed = 0
    for number, reason in found[:max_requests]:
        if dry_run:
            print(
                f"would request review from {reviewer} on #{number}: {reason}", file=out
            )
            continue
        try:
            gh.request_review(repo, number, reviewer)
        except RequestError as e:
            failed += 1
            print(f"could not request review on #{number}: {e}", file=sys.stderr)
            continue
        print(f"requested review from {reviewer} on #{number}: {reason}", file=out)
    if len(found) > max_requests:
        later = " ".join(f"#{n}" for n, _ in found[max_requests:])
        print(
            f"capped at {max_requests} per run; leaving {later} for the next one",
            file=out,
        )
    return failed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--repo", required=True, help="OWNER/NAME of the PR repository")
    parser.add_argument(
        "--reviewer", required=True, help="the reviewer account's login"
    )
    parser.add_argument("--max-age-days", type=float, default=float(
        os.environ.get("REQUEST_REVIEWS_MAX_AGE_DAYS", DEFAULT_MAX_AGE_DAYS)))  # fmt: skip
    parser.add_argument("--max-requests", type=int, default=int(
        os.environ.get("REQUEST_REVIEWS_MAX_REQUESTS", DEFAULT_MAX_REQUESTS)))  # fmt: skip
    parser.add_argument(
        "--no-new-commits",
        action="store_true",
        help="do not request a review just because a reviewed PR has new commits",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="say what would be requested, request nothing",
    )
    args = parser.parse_args(argv)

    stamp = datetime.now(timezone.utc)
    try:
        members = org_gate.load_members()
        failed = run(
            GitHub(), args.repo, args.reviewer, members, stamp,
            args.max_age_days, args.max_requests, args.dry_run, sys.stdout,
            new_commits=not args.no_new_commits,
        )  # fmt: skip
    except org_gate.OrgGateError as e:
        print(
            f"[{stamp:{TIME_FORMAT}}] request-reviews: org gate: {e}", file=sys.stderr
        )
        return 1
    except (RequestError, OSError, ValueError, subprocess.SubprocessError) as e:
        print(
            f"[{stamp:{TIME_FORMAT}}] request-reviews: could not ask {args.repo}: {e}",
            file=sys.stderr,
        )
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
