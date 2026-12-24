"""Requesting a review from the reviewer account without a privileged workflow.

scripts/lib/request_reviews.py decides which open PRs need a request; the first
half runs it against a fake GitHub. The second half runs the real script with a
stub gh, so nothing here talks to GitHub.
"""

import io
import json
import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone

import pytest
from conftest import SCRIPTS_DIR

sys.path.insert(0, SCRIPTS_DIR)
from lib import request_reviews as rr  # noqa: E402

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
BOT = "the-reviewer"
MEMBERS = {"alice", "bob", BOT}
REPO = "org/proj"
HEAD = "a" * 40
OLD_HEAD = "b" * 40


def pr(
    number=1,
    author="alice",
    draft=False,
    head=HEAD,
    requested=(),
    review=None,
    ready=None,
    state="COMMENTED",
    updated="2026-12-04T11:00:00Z",
):
    """A PR node as the GraphQL query returns it. `review` is (submittedAt, commit); `state` is its state."""
    return {
        "number": number,
        "isDraft": draft,
        "updatedAt": updated,
        "headRefOid": head,
        "author": {"login": author} if author else None,
        "reviewRequests": {
            "nodes": [
                {"requestedReviewer": {"__typename": "User", "login": login}}
                for login in requested
            ]
            + [{"requestedReviewer": {"__typename": "Team"}}]  # a team has no login
        },
        "reviews": {
            "nodes": [
                {
                    "state": state,
                    "submittedAt": review[0],
                    "commit": {"oid": review[1]},
                }
            ]
            if review
            else []
        },
        "timelineItems": {"nodes": [{"createdAt": ready}] if ready else []},
    }


def why(node, members=MEMBERS):
    return rr.decide(node, BOT, members)


class TestWhatNeedsARequest:
    def test_a_new_pull_request_from_a_member(self):
        assert why(pr()) == "new pull request"

    def test_a_pull_request_from_outside_the_org_is_left_alone(self):
        assert why(pr(author="mallory")) is None

    def test_a_ghost_author_is_left_alone(self):
        """A deleted account has no login."""
        assert why(pr(author=None)) is None

    def test_membership_ignores_case(self):
        assert why(pr(author="Alice")) == "new pull request"

    def test_the_reviewers_own_pull_request_is_left_alone(self):
        """A PR cannot ask its own author for a review."""
        assert why(pr(author=BOT)) is None
        assert why(pr(author=BOT.upper())) is None

    def test_a_draft_is_left_alone(self):
        assert why(pr(draft=True)) is None

    def test_a_draft_with_commits_since_a_review_is_still_left_alone(self):
        node = pr(draft=True, head=HEAD, review=("2026-12-04T09:00:00Z", OLD_HEAD))
        assert why(node) is None

    def test_a_pull_request_already_waiting_on_the_reviewer_is_left_alone(self):
        assert why(pr(requested=[BOT])) is None
        assert why(pr(requested=[BOT.upper()])) is None

    def test_a_request_to_someone_else_does_not_count(self):
        assert why(pr(requested=["bob"])) == "new pull request"

    def test_a_draft_marked_ready_is_requested(self):
        """It was a draft, so it was never asked; now it is ready."""
        assert why(pr(ready="2026-12-04T10:00:00Z")) == "marked ready for review"

    def test_new_commits_after_a_review_are_requested(self):
        node = pr(head=HEAD, review=("2026-12-04T09:00:00Z", OLD_HEAD))
        assert why(node) == "new commits since the last review"

    def test_new_commits_are_left_alone_when_the_profile_turns_them_off(self):
        """brave-core: a push must not queue the reviewer, which reads a request
        as a person asking whether their fix worked."""
        node = pr(head=HEAD, review=("2026-12-04T09:00:00Z", OLD_HEAD))
        assert rr.decide(node, BOT, MEMBERS, new_commits=False) is None

    def test_the_other_reasons_stand_when_new_commits_are_off(self):
        def off(node):
            return rr.decide(node, BOT, MEMBERS, new_commits=False)

        assert off(pr()) == "new pull request"
        assert off(pr(ready="2026-12-04T10:00:00Z")) == "marked ready for review"
        back = pr(
            head=OLD_HEAD,
            review=("2026-12-04T09:00:00Z", HEAD),
            ready="2026-12-04T10:00:00Z",
        )
        assert off(back) == "marked ready for review again"
        assert off(pr(draft=True, review=("2026-12-04T09:00:00Z", OLD_HEAD))) is None

    def test_a_reviewed_head_is_left_alone(self):
        """GitHub drops the request on a review, so this is what keeps a PR the
        reviewer already answered from being asked again on every poll."""
        assert why(pr(review=("2026-12-04T09:00:00Z", HEAD))) is None

    def test_a_draft_that_comes_back_after_a_review_is_requested(self):
        """Reviewed, turned back into a draft, marked ready with no new commit."""
        node = pr(review=("2026-12-04T09:00:00Z", HEAD), ready="2026-12-04T10:00:00Z")
        assert why(node) == "marked ready for review again"

    def test_an_approved_head_marked_ready_later_is_left_alone(self):
        """Approved as a draft, then marked ready: nothing changed to review."""
        node = pr(
            review=("2026-12-04T09:00:00Z", HEAD),
            state="APPROVED",
            ready="2026-12-04T10:00:00Z",
        )
        assert why(node) is None
        assert rr.decide(node, BOT, MEMBERS, new_commits=False) is None

    def test_an_approval_of_an_older_head_marked_ready_is_requested(self):
        node = pr(
            head=HEAD,
            review=("2026-12-04T09:00:00Z", OLD_HEAD),
            state="APPROVED",
            ready="2026-12-04T10:00:00Z",
        )
        assert why(node) == "new commits since the last review"
        assert (
            rr.decide(node, BOT, MEMBERS, new_commits=False)
            == "marked ready for review again"
        )

    def test_other_review_states_on_the_head_marked_ready_are_requested(self):
        for state in ("CHANGES_REQUESTED", "COMMENTED", "DISMISSED"):
            node = pr(
                review=("2026-12-04T09:00:00Z", HEAD),
                state=state,
                ready="2026-12-04T10:00:00Z",
            )
            assert why(node) == "marked ready for review again", state

    def test_never_reviewed_and_marked_ready_is_requested(self):
        assert why(pr(ready="2026-12-04T10:00:00Z")) == "marked ready for review"

    def test_the_query_asks_for_the_review_state(self):
        assert "nodes { state submittedAt" in rr.QUERY

    def test_a_ready_event_before_the_review_is_not_new(self):
        node = pr(review=("2026-12-04T10:00:00Z", HEAD), ready="2026-12-04T09:00:00Z")
        assert why(node) is None

    def test_a_review_with_no_commit_counts_as_a_different_head(self):
        node = pr()
        node["reviews"]["nodes"] = [
            {"submittedAt": "2026-12-04T09:00:00Z", "commit": None}
        ]
        assert why(node) == "new commits since the last review"


class FakeGitHub:
    def __init__(self, pages, fail_on=()):
        self._pages = pages
        self.fail_on = set(fail_on)
        self.requested = []
        self.pages_read = 0

    def pages(self, repo, reviewer):
        for page in self._pages:
            self.pages_read += 1
            yield page

    def request_review(self, repo, number, reviewer):
        if number in self.fail_on:
            raise rr.RequestError("403")
        self.requested.append((repo, number, reviewer))


def sweep(gh, **kwargs):
    out = io.StringIO()
    args = dict(max_age_days=3, max_requests=10, dry_run=False)
    args.update(kwargs)
    failed = rr.run(gh, REPO, BOT, MEMBERS, NOW, out=out, **args)
    return failed, out.getvalue()


class TestTheSweep:
    def test_it_requests_only_what_needs_it(self):
        gh = FakeGitHub(
            [
                [
                    pr(1),
                    pr(2, draft=True),
                    pr(3, author="mallory"),
                    pr(4, requested=[BOT]),
                    pr(5, review=("2026-12-04T09:00:00Z", HEAD)),
                    pr(6, head=HEAD, review=("2026-12-04T09:00:00Z", OLD_HEAD)),
                ]
            ]
        )
        failed, out = sweep(gh)
        assert failed == 0
        assert [n for _, n, _ in gh.requested] == [1, 6]
        assert "#1: new pull request" in out
        assert "#6: new commits since the last review" in out

    def test_a_dry_run_requests_nothing(self):
        gh = FakeGitHub([[pr(1)]])
        failed, out = sweep(gh, dry_run=True)
        assert failed == 0 and gh.requested == []
        assert "would request review from the-reviewer on #1" in out

    def test_nothing_to_do_says_nothing(self):
        """It runs every five minutes. Silence is what keeps the log readable."""
        failed, out = sweep(FakeGitHub([[pr(1, draft=True)]]))
        assert (failed, out) == (0, "")

    def test_old_pull_requests_are_not_looked_at(self):
        """A machine that was off for a week must not request a hundred reviews."""
        gh = FakeGitHub(
            [[pr(1), pr(2, updated="2026-11-20T00:00:00Z"), pr(3)], [pr(4)]]
        )
        sweep(gh)
        assert [n for _, n, _ in gh.requested] == [1]
        assert gh.pages_read == 1, (
            "pages are newest first: nothing after a stale one is read"
        )

    def test_it_pages_until_it_reaches_a_stale_pull_request(self):
        gh = FakeGitHub([[pr(1)], [pr(2)], [pr(3, updated="2026-11-01T00:00:00Z")]])
        sweep(gh)
        assert [n for _, n, _ in gh.requested] == [1, 2]

    def test_a_run_makes_at_most_the_cap(self):
        gh = FakeGitHub([[pr(n) for n in range(1, 6)]])
        _, out = sweep(gh, max_requests=2)
        assert [n for _, n, _ in gh.requested] == [1, 2]
        assert "capped at 2 per run; leaving #3 #4 #5" in out

    def test_a_failed_request_does_not_stop_the_rest_and_fails_the_run(self, capsys):
        gh = FakeGitHub([[pr(1), pr(2)]], fail_on=[1])
        failed, _ = sweep(gh)
        assert failed == 1
        assert [n for _, n, _ in gh.requested] == [2]
        assert "could not request review on #1: 403" in capsys.readouterr().err


# --- the real script, with a stub gh ------------------------------------------

STUB_GH = """#!/bin/bash
# Records every call. `api graphql` answers with $STUB_GRAPHQL; the POST is logged.
echo "$*" | tr '\n' ' ' >> "$STUB_LOG"; echo >> "$STUB_LOG"
if [ "$1 $2" = "api graphql" ]; then
  [ -n "$STUB_FAIL" ] && { echo "HTTP 502" >&2; exit 1; }
  cat "$STUB_GRAPHQL"
  exit 0
fi
exit 0
"""


@pytest.fixture
def script_env(tmp_dir):
    bindir = os.path.join(tmp_dir, "bin")
    os.makedirs(bindir)
    gh = os.path.join(bindir, "gh")
    with open(gh, "w") as f:
        f.write(STUB_GH)
    os.chmod(gh, os.stat(gh).st_mode | stat.S_IXUSR)
    members = os.path.join(tmp_dir, "members.txt")
    with open(members, "w") as f:
        f.write("alice\nbob\n")
    # load-config.sh reads config.json beside the scripts, so the script runs
    # from a copy of them with a config of its own.
    bot = os.path.join(tmp_dir, "bot")
    shutil.copytree(
        SCRIPTS_DIR,
        os.path.join(bot, "scripts"),
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    script = os.path.join(bot, "scripts", "request-reviews.sh")
    config = os.path.join(bot, "config.json")
    with open(config, "w") as f:
        json.dump(
            {
                "project": {
                    "name": "p",
                    "org": "org",
                    "prRepository": REPO,
                    "issueRepository": REPO,
                },
                "reviewer": {"username": BOT},
            },
            f,
        )
    answer = os.path.join(tmp_dir, "answer.json")
    log = os.path.join(tmp_dir, "gh.log")
    env = {
        **os.environ,
        "PATH": bindir + os.pathsep + os.environ["PATH"],
        "BOT_ORG_MEMBERS_FILE": members,
        "STUB_GRAPHQL": answer,
        "STUB_LOG": log,
        "STUB_FAIL": "",
    }
    env.pop("BOT_CONFIG_FILE", None)
    env.pop("REVIEWER_AGENT", None)

    def run(nodes, *args, **extra):
        # A dict is the whole answer, for the cases that are not a page of PRs.
        body = nodes if isinstance(nodes, dict) else {
            "data": {
                "repository": {
                    "pullRequests": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": nodes,
                    }
                }
            }
        }  # fmt: skip
        with open(answer, "w") as f:
            json.dump(body, f)
        result = subprocess.run(
            [script, *args],
            capture_output=True,
            text=True,
            env={**env, **extra},
        )
        calls = (
            [c.strip() for c in open(log).read().splitlines()]
            if os.path.exists(log)
            else []
        )
        return result, calls

    return run


def fresh(**kw):
    """A PR updated just now, so the age window never hides it from a test."""
    kw.setdefault("updated", datetime.now(timezone.utc).strftime(rr.TIME_FORMAT))
    return pr(**kw)


class TestTheScript:
    def test_it_requests_a_review_on_a_members_new_pull_request(self, script_env):
        result, calls = script_env([fresh(number=7)])
        assert result.returncode == 0, result.stderr
        assert (
            "requested review from the-reviewer on #7: new pull request"
            in result.stdout
        )
        posts = [c for c in calls if "requested_reviewers" in c]
        assert posts == [
            f"api --method POST repos/{REPO}/pulls/7/requested_reviewers -f reviewers[]={BOT}"
        ]

    def test_it_asks_about_the_configured_repo_and_reviewer(self, script_env):
        _, calls = script_env([])
        (query,) = [c for c in calls if c.startswith("api graphql")]
        assert "owner=org" in query and "name=proj" in query
        assert f"reviewer={BOT}" in query

    def test_a_draft_and_a_stranger_get_no_request(self, script_env):
        result, calls = script_env(
            [fresh(number=1, draft=True), fresh(number=2, author="mallory")]
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        assert not [c for c in calls if "requested_reviewers" in c]

    def test_dry_run_makes_no_request(self, script_env):
        result, calls = script_env([fresh(number=7)], "--dry-run")
        assert result.returncode == 0, result.stderr
        assert "would request review" in result.stdout
        assert not [c for c in calls if "requested_reviewers" in c]

    def test_the_profile_can_turn_off_the_new_commits_request(
        self, script_env, tmp_dir
    ):
        """brave-core sets requestReviewsOnNewCommits: false; bravebot does not."""
        pushed = fresh(number=8, head=HEAD, review=("2026-12-04T09:00:00Z", OLD_HEAD))
        new = fresh(number=9)
        profile_dir = os.path.join(tmp_dir, "bot", "projects", "p")
        os.makedirs(profile_dir)
        config = os.path.join(tmp_dir, "bot", "config.json")
        with open(config) as f:
            cfg = json.load(f)
        cfg["project"]["profile"] = "p"
        with open(config, "w") as f:
            json.dump(cfg, f)

        def posted(profile):
            with open(os.path.join(profile_dir, "profile.json"), "w") as f:
                json.dump(profile, f)
            log = os.path.join(tmp_dir, "gh.log")
            if os.path.exists(log):
                os.remove(log)  # the stub appends across runs
            result, calls = script_env([pushed, new])
            assert result.returncode == 0, result.stderr
            return [c.split("/")[-2] for c in calls if "requested_reviewers" in c]

        assert posted({"requestReviews": True}) == ["8", "9"]
        assert posted(
            {"requestReviews": True, "requestReviewsOnNewCommits": False}
        ) == ["9"]

    def test_a_failed_query_requests_nothing_and_says_why(self, script_env):
        result, calls = script_env([fresh(number=7)], STUB_FAIL="1")
        assert result.returncode == 1
        assert "could not ask org/proj" in result.stderr
        assert "HTTP 502" in result.stderr
        assert not [c for c in calls if "requested_reviewers" in c]

    def test_a_missing_members_file_requests_nothing(self, script_env, tmp_dir):
        """It fails closed, like every review job: no list, no requests."""
        result, calls = script_env(
            [fresh(number=7)],
            BOT_ORG_MEMBERS_FILE=os.path.join(tmp_dir, "nope.txt"),
        )
        assert result.returncode == 1
        assert "org gate" in result.stderr
        assert not [c for c in calls if "requested_reviewers" in c]

    def test_a_graphql_error_requests_nothing(self, script_env):
        result, calls = script_env({"errors": [{"message": "rate limited"}]})
        assert result.returncode == 1
        assert "rate limited" in result.stderr
        assert not [c for c in calls if "requested_reviewers" in c]
