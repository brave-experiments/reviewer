"""scripts/enqueue-approved.py: queue a PR for merge once every reviewer account
approved it. The decision is a script's, so no model reads the PR and the same
PR always gets the same answer."""

import json
import os

import pytest
from conftest import SCRIPTS_DIR, _load_module

HEAD = "a" * 40
BOTS = ["bot-one", "bot-two"]


@pytest.fixture(scope="module")
def enqueue():
    return _load_module(
        "enqueue_approved", os.path.join(SCRIPTS_DIR, "enqueue-approved.py")
    )


def review(login, state="APPROVED", oid=HEAD):
    return {"state": state, "author": {"login": login}, "commit": {"oid": oid}}


def pr(**changes):
    """A PR both bots approved at its head: the one case that is queued."""
    base = {
        "state": "OPEN",
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "headRefOid": HEAD,
        "isInMergeQueue": False,
        "autoMergeRequest": None,
        "labels": {"pageInfo": {"hasNextPage": False}, "nodes": []},
        "latestReviews": {"nodes": [review("bot-one"), review("bot-two")]},
        "reviewThreads": {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"isResolved": True}],
        },
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]},
    }
    base.update(changes)
    return base


class TestDecide:
    def test_every_account_approved_at_the_head_is_queued(self, enqueue):
        assert enqueue.decide(pr(), BOTS) == (True, "")

    def test_the_human_review_label_stops_it(self, enqueue):
        labels = {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"name": "human-review-required"}],
        }
        ok, reason = enqueue.decide(pr(labels=labels), BOTS)
        assert not ok and "human-review-required" in reason

    def test_the_label_is_matched_whatever_its_case(self, enqueue):
        labels = {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"name": "Human-Review-Required"}],
        }
        assert not enqueue.decide(pr(labels=labels), BOTS)[0]

    def test_other_labels_do_not_stop_it(self, enqueue):
        labels = {"pageInfo": {"hasNextPage": False}, "nodes": [{"name": "docs-only"}]}
        assert enqueue.decide(pr(labels=labels), BOTS)[0]

    def test_labels_not_all_read_stop_it(self, enqueue):
        """A label on a second page could be the one that stops the merge."""
        labels = {"pageInfo": {"hasNextPage": True}, "nodes": []}
        assert not enqueue.decide(pr(labels=labels), BOTS)[0]

    def test_one_account_not_approving_stops_it(self, enqueue):
        reviews = {"nodes": [review("bot-one")]}
        ok, reason = enqueue.decide(pr(latestReviews=reviews), BOTS)
        assert not ok and "bot-two has not approved" in reason

    def test_a_comment_after_an_approval_is_not_an_approval(self, enqueue):
        reviews = {"nodes": [review("bot-one"), review("bot-two", "COMMENTED")]}
        assert not enqueue.decide(pr(latestReviews=reviews), BOTS)[0]

    def test_an_approval_of_an_older_commit_stops_it(self, enqueue):
        reviews = {"nodes": [review("bot-one"), review("bot-two", oid="b" * 40)]}
        ok, reason = enqueue.decide(pr(latestReviews=reviews), BOTS)
        assert not ok and "not of the head commit" in reason

    def test_logins_are_compared_without_case(self, enqueue):
        reviews = {"nodes": [review("Bot-One"), review("BOT-TWO")]}
        assert enqueue.decide(pr(latestReviews=reviews), BOTS)[0]

    def test_a_person_requesting_changes_stops_it(self, enqueue):
        reviews = {
            "nodes": [
                review("bot-one"),
                review("bot-two"),
                review("alice", "CHANGES_REQUESTED"),
            ]
        }
        ok, reason = enqueue.decide(pr(latestReviews=reviews), BOTS)
        assert not ok and "requests changes" in reason

    def test_a_person_approving_beside_the_bots_is_fine(self, enqueue):
        reviews = {"nodes": [review("bot-one"), review("bot-two"), review("alice")]}
        assert enqueue.decide(pr(latestReviews=reviews), BOTS)[0]

    def test_an_unresolved_thread_stops_it(self, enqueue):
        threads = {"pageInfo": {"hasNextPage": False}, "nodes": [{"isResolved": False}]}
        ok, reason = enqueue.decide(pr(reviewThreads=threads), BOTS)
        assert not ok and "unresolved" in reason

    def test_threads_not_all_read_stop_it(self, enqueue):
        threads = {"pageInfo": {"hasNextPage": True}, "nodes": []}
        assert not enqueue.decide(pr(reviewThreads=threads), BOTS)[0]

    @pytest.mark.parametrize(
        "changes",
        [
            {"state": "CLOSED"},
            {"state": "MERGED"},
            {"isDraft": True},
            {"mergeable": "CONFLICTING"},
            {"mergeable": "UNKNOWN"},
            {"isInMergeQueue": True},
            {"autoMergeRequest": {"enabledAt": "2026-12-04T00:00:00Z"}},
        ],
    )
    def test_a_pr_that_cannot_or_need_not_merge_is_left(self, enqueue, changes):
        assert not enqueue.decide(pr(**changes), BOTS)[0]

    def test_a_failed_check_stops_it(self, enqueue):
        commits = {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]}
        assert not enqueue.decide(pr(commits=commits), BOTS)[0]

    def test_a_check_still_running_is_left_to_github(self, enqueue):
        commits = {"nodes": [{"commit": {"statusCheckRollup": {"state": "PENDING"}}}]}
        assert enqueue.decide(pr(commits=commits), BOTS)[0]

    def test_no_configured_account_queues_nothing(self, enqueue):
        assert not enqueue.decide(pr(), [])[0]


class TestAccounts:
    @staticmethod
    def _config(path, repo, username):
        with open(path, "w") as f:
            json.dump(
                {"project": {"prRepository": repo}, "reviewer": {"username": username}},
                f,
            )

    def test_every_config_for_the_repository_counts(self, enqueue, tmp_dir):
        self._config(os.path.join(tmp_dir, "config.json"), "o/r", "Bot-One")
        self._config(os.path.join(tmp_dir, "config.two.json"), "o/r", "bot-two")
        assert enqueue.bot_accounts("o/r", tmp_dir) == ["bot-one", "bot-two"]

    def test_a_config_for_another_repository_does_not(self, enqueue, tmp_dir):
        self._config(os.path.join(tmp_dir, "config.json"), "o/r", "bot-one")
        self._config(os.path.join(tmp_dir, "config.core.json"), "o/other", "bot-core")
        assert enqueue.bot_accounts("o/r", tmp_dir) == ["bot-one"]

    def test_the_example_and_a_broken_file_are_skipped(self, enqueue, tmp_dir):
        self._config(os.path.join(tmp_dir, "config.example.json"), "o/r", "example")
        with open(os.path.join(tmp_dir, "config.bad.json"), "w") as f:
            f.write("{")
        self._config(os.path.join(tmp_dir, "config.json"), "o/r", "bot-one")
        assert enqueue.bot_accounts("o/r", tmp_dir) == ["bot-one"]


class TestProcess:
    @staticmethod
    def _gh(calls, pull):
        def gh(arguments):
            calls.append(arguments)
            if arguments[0] == "api":
                return json.dumps({"data": {"repository": {"pullRequest": pull}}})
            return ""

        return gh

    def test_the_merge_is_pinned_to_the_head_that_was_read(self, enqueue):
        calls = []
        queued, _ = enqueue.process("o/r", 7, BOTS, gh=self._gh(calls, pr()))
        assert queued
        assert calls[-1] == [
            "pr",
            "merge",
            "7",
            "--repo",
            "o/r",
            "--match-head-commit",
            HEAD,
        ]

    def test_no_merge_strategy_is_chosen(self, enqueue):
        calls = []
        enqueue.process("o/r", 7, BOTS, gh=self._gh(calls, pr()))
        assert not {"--squash", "--merge", "--rebase", "--admin"} & set(calls[-1])

    def test_a_refused_pr_runs_no_merge(self, enqueue):
        calls = []
        labels = {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"name": "human-review-required"}],
        }
        queued, reason = enqueue.process(
            "o/r", 7, BOTS, gh=self._gh(calls, pr(labels=labels))
        )
        assert not queued and "human-review-required" in reason
        assert all(call[0] == "api" for call in calls)

    def test_a_dry_run_runs_no_merge(self, enqueue):
        calls = []
        queued, _ = enqueue.process(
            "o/r", 7, BOTS, dry_run=True, gh=self._gh(calls, pr())
        )
        assert queued and all(call[0] == "api" for call in calls)

    def test_a_gh_failure_is_a_reason_not_a_crash(self, enqueue):
        def gh(arguments):
            raise enqueue.GhFailed("gh exited 1: boom")

        assert enqueue.process("o/r", 7, BOTS, gh=gh) == (False, "gh exited 1: boom")

    def test_gh_refusing_the_merge_is_reported(self, enqueue):
        def gh(arguments):
            if arguments[0] == "api":
                return json.dumps({"data": {"repository": {"pullRequest": pr()}}})
            raise enqueue.GhFailed("gh exited 1: head changed")

        queued, reason = enqueue.process("o/r", 7, BOTS, gh=gh)
        assert not queued and "head changed" in reason


class TestProfiles:
    def test_bravebot_turns_it_on_and_brave_core_does_not(self):
        from lib.load_config import load_profile, review_enqueue_when_approved

        root = os.path.join(SCRIPTS_DIR, os.pardir)
        for name, expected in (
            ("bravebot", True),
            ("brave-core", False),
            ("default", False),
        ):
            profile = load_profile({"project": {"profile": name}}, root)
            assert review_enqueue_when_approved(profile) is expected, name

    @pytest.mark.parametrize("value", ["true", 1, None, "yes"])
    def test_only_a_json_true_counts(self, value):
        from lib.load_config import review_enqueue_when_approved

        assert (
            review_enqueue_when_approved({"review": {"enqueueWhenApproved": value}})
            is False
        )

    def test_the_script_does_nothing_where_the_profile_is_off(
        self, enqueue, monkeypatch, capsys
    ):
        """The test config uses the default profile, which does not enable it."""
        monkeypatch.setattr(enqueue, "process", lambda *a, **k: pytest.fail("ran"))
        monkeypatch.setattr("sys.argv", ["enqueue-approved.py", "7"])
        with pytest.raises(SystemExit) as stopped:
            enqueue.main()
        assert stopped.value.code == 1
        assert "not enabled" in json.loads(capsys.readouterr().out)["reason"]
