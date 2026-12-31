"""Findings a review leaves out are kept and said by a later one."""

import json
import os
import shutil
import subprocess
import sys

import pytest
from conftest import ROOT_DIR, SKILLS_DIR, _load_module

SKILL_DIR = os.path.join(SKILLS_DIR, "review-prs")
URL = "https://github.com/o/r/blob/master/docs/rules"


@pytest.fixture(scope="module")
def post():
    return _load_module("post_review", os.path.join(SKILL_DIR, "post-review.py"))


@pytest.fixture(scope="module")
def sel():
    return _load_module(
        "select_candidates", os.path.join(SKILL_DIR, "select-candidates.py")
    )


WORDS = ["amber", "basalt", "cobalt", "dahlia", "ember", "fennel", "garnet", "heron"]


def finding(n, severity, file="a.cc"):
    return {
        "file": file,
        "line": n,
        "severity": severity,
        "rule": f"rule {n}",
        "rule_link": f"{URL}/{n}.md",
        "issue": "i",
        "draft_comment": " ".join(
            f"{WORDS[(n * k + k) % len(WORDS)]}{n}" for k in (1, 2, 3, 5)
        ),
    }


def mediums(n=3):
    return [finding(i, "medium") for i in range(1, n + 1)]


class TestPrioritise:
    def test_nits_are_left_out_beside_three_higher_comments(self, post):
        kept, dropped = post.prioritize_violations(mediums() + [finding(9, "low")])
        assert [v["severity"] for v in kept] == ["medium"] * 3 and dropped == 1

    def test_nits_are_kept_without_a_threshold(self, post):
        kept, dropped = post.prioritize_violations(
            mediums() + [finding(9, "low")], nit_threshold=None
        )
        assert [v["severity"] for v in kept] == ["medium"] * 3 + ["low"]
        assert dropped == 0

    def test_a_cap_still_applies_without_a_threshold(self, post):
        kept, dropped = post.prioritize_violations(
            mediums() + [finding(9, "low")], limit=3, nit_threshold=None
        )
        assert len(kept) == 3 and dropped == 1

    def test_the_findings_left_out_are_returned(self, post):
        low = finding(9, "low")
        kept, left_out = post.split_violations(mediums() + [low], 25, 3)
        assert left_out == [low]


class TestSelect:
    def test_a_nit_reaches_the_validator_beside_three_mediums(self, sel, tmp_path):
        findings = mediums() + [finding(9, "low")]
        kb = tmp_path / "kb.json"
        kb.write_text(
            json.dumps({v["rule_link"]: {"name": "n", "text": "t"} for v in findings})
        )
        kept = sel.select(
            {"hasApproval": False, "knowledge_base_file": str(kb)}, findings, [], ""
        )
        assert [v["severity"] for v in kept] == ["medium"] * 3 + ["low"]


class TestUpdateCache:
    @pytest.fixture
    def bot(self, tmp_dir):
        skill = os.path.join(tmp_dir, ".claude", "skills", "review-prs")
        os.makedirs(skill)
        shutil.copy(os.path.join(SKILL_DIR, "update-cache.py"), skill)
        os.symlink(
            os.path.abspath(os.path.join(ROOT_DIR, "scripts")),
            os.path.join(tmp_dir, "scripts"),
        )
        os.makedirs(os.path.join(tmp_dir, ".ignore"))
        return tmp_dir

    def run(self, bot, hashes, deferred):
        files = {}
        for name, data in (("hashes", hashes), ("deferred", deferred)):
            files[name] = os.path.join(bot, f"{name}.json")
            with open(files[name], "w") as f:
                json.dump(data, f)
        r = subprocess.run(
            [
                sys.executable,
                os.path.join(bot, ".claude", "skills", "review-prs", "update-cache.py"),
                "7",
                "sha",
                f"--file-hashes={files['hashes']}",
                f"--deferred={files['deferred']}",
            ],
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0, r.stderr
        with open(os.path.join(bot, ".ignore", "review-prs-cache.json")) as f:
            return json.load(f).get("_deferred", {})

    def test_a_finding_is_kept_with_the_hash_of_its_file(self, bot):
        stored = self.run(bot, {"a.cc": "h1"}, {"add": [finding(1, "low")]})
        [kept] = stored["7"]["findings"]
        assert kept["file_hash"] == "h1" and kept["draft_comment"].startswith("cobalt1")

    def test_findings_accumulate_across_reviews(self, bot):
        self.run(bot, {"a.cc": "h1"}, {"add": [finding(1, "low")]})
        stored = self.run(bot, {"a.cc": "h1"}, {"add": [finding(2, "low")]})
        assert [f["line"] for f in stored["7"]["findings"]] == [1, 2]

    def test_a_finding_in_a_file_that_changed_is_dropped(self, bot):
        self.run(bot, {"a.cc": "h1", "b.cc": "x"}, {"add": [finding(1, "low")]})
        stored = self.run(
            bot,
            {"a.cc": "h2", "b.cc": "x"},
            {"add": [finding(2, "low", file="b.cc")]},
        )
        assert [(f["file"], f["line"]) for f in stored["7"]["findings"]] == [
            ("b.cc", 2)
        ]

    def test_a_finding_that_was_posted_is_removed(self, bot):
        low = finding(1, "low")
        self.run(bot, {"a.cc": "h1"}, {"add": [low]})
        stored = self.run(
            bot, {"a.cc": "h1"}, {"remove": [f"a.cc:1:{low['rule_link']}"]}
        )
        assert stored == {}


class TestLoadDeferred:
    def test_only_findings_whose_file_is_unchanged_are_returned(
        self, post, tmp_path, monkeypatch
    ):
        cache = tmp_path / "cache.json"
        cache.write_text(
            json.dumps(
                {
                    "_deferred": {
                        "7": {
                            "findings": [
                                dict(finding(1, "low"), file_hash="h1"),
                                dict(finding(2, "low", file="b.cc"), file_hash="h2"),
                            ]
                        }
                    }
                }
            )
        )
        hashes = tmp_path / "hashes.json"
        hashes.write_text(json.dumps({"a.cc": "h1", "b.cc": "changed"}))
        monkeypatch.setattr(post, "CACHE_PATH", str(cache))
        assert [f["line"] for f in post.load_deferred(7, str(hashes))] == [1]
        assert post.load_deferred(8, str(hashes)) == []
        assert post.load_deferred(7, str(tmp_path / "missing.json")) == []


class TestProcessPr:
    PR = {"number": 7, "title": "t", "headRefOid": "abcdef1234567890", "author": "dev"}

    @pytest.fixture
    def run(self, post, monkeypatch):
        state = {"deferred": [], "posted": [], "events": [], "added": [], "removed": []}
        monkeypatch.setattr(post, "update_cache", lambda *a, **k: None)
        monkeypatch.setattr(post, "fetch_existing_comments", lambda r, n: [])
        monkeypatch.setattr(post, "check_can_approve", lambda n, b, **k: True)
        monkeypatch.setattr(post, "validate_rule_link", lambda v: True)
        monkeypatch.setattr(post, "settle_open_threads", lambda threads: ([], []))
        monkeypatch.setattr(post, "enqueue_when_approved", lambda n: None)
        monkeypatch.setattr(post, "load_deferred", lambda n, f: list(state["deferred"]))
        monkeypatch.setattr(
            post,
            "write_deferred",
            lambda n, sha, f, add=(), remove=(): (
                state["added"].extend(add),
                state["removed"].extend(remove),
            ),
        )

        def post_batch(repo, n, vs, sha, event="COMMENT"):
            state["posted"].append([v["severity"] for v in vs])
            state["events"].append("post")
            return "url", len(vs)

        monkeypatch.setattr(post, "post_batch_review", post_batch)
        monkeypatch.setattr(
            post,
            "submit_approval",
            lambda repo, n, sha: state["events"].append("approve") or "url",
        )
        state["go"] = lambda violations: post.process_pr(
            dict(self.PR, violations=violations), "o/r", "bot", True
        )
        return state

    def test_nits_left_out_beside_higher_comments_are_kept(self, run):
        run["go"](mediums() + [finding(9, "low")])
        assert run["posted"] == [["medium"] * 3]
        assert [v["line"] for v in run["added"]] == [9]

    def test_a_review_that_leaves_nothing_out_keeps_nothing(self, run):
        run["go"](mediums(2))
        assert run["added"] == []

    def test_kept_nits_are_posted_once_nothing_blocks_and_the_pr_is_approved(self, run):
        run["deferred"] = [dict(finding(9, "low"), file_hash="h")]
        result = run["go"]([])
        assert run["posted"] == [["low"]] and run["events"] == ["post", "approve"]
        assert result["status"] == "approved"
        assert [k.split(":")[1] for k in run["removed"]] == ["9"]

    def test_kept_nits_wait_while_a_comment_blocks(self, run):
        run["deferred"] = [dict(finding(9, "low"), file_hash="h")]
        run["go"](mediums(1))
        assert run["posted"] == [["medium"]] and run["removed"] == []

    def test_kept_nits_wait_while_an_earlier_comment_is_open(
        self, run, post, monkeypatch
    ):
        run["deferred"] = [dict(finding(9, "low"), file_hash="h")]
        open_thread = {"path": "a.cc", "line": 1, "reason": "still"}
        monkeypatch.setattr(post, "settle_open_threads", lambda t: ([], [open_thread]))
        run["go"]([])
        assert run["posted"] == [] and run["removed"] == []

    def test_a_nit_this_review_left_out_is_not_posted_by_it(self, run):
        run["deferred"] = [dict(finding(9, "low"), file_hash="h")]
        run["go"]([finding(i, "low", file="b.cc") for i in range(1, 30)])
        assert all(s == "low" for batch in run["posted"] for s in batch)
        assert sum(len(b) for b in run["posted"]) == 25

    def test_a_nit_already_said_is_dropped_from_the_cache_without_posting(
        self, run, post, monkeypatch
    ):
        low = dict(finding(9, "low"), file_hash="h")
        run["deferred"] = [low]
        monkeypatch.setattr(
            post, "deduplicate_violations", lambda vs, existing, user: []
        )
        result = run["go"]([])
        assert run["posted"] == [] and run["events"] == ["approve"]
        assert result["status"] == "approved"
        assert [k.split(":")[1] for k in run["removed"]] == ["9"]


class TestRounds:
    """A nit is said once however many reviews follow."""

    PR = TestProcessPr.PR

    @pytest.fixture
    def rounds(self, post, monkeypatch):
        cache = {"findings": {}}
        said = []
        monkeypatch.setattr(post, "update_cache", lambda *a, **k: None)
        monkeypatch.setattr(post, "check_can_approve", lambda n, b, **k: True)
        monkeypatch.setattr(post, "validate_rule_link", lambda v: True)
        monkeypatch.setattr(post, "settle_open_threads", lambda threads: ([], []))
        monkeypatch.setattr(post, "enqueue_when_approved", lambda n: None)
        monkeypatch.setattr(post, "submit_approval", lambda repo, n: "url")
        monkeypatch.setattr(
            post,
            "fetch_existing_comments",
            lambda r, n: [
                {"path": v["file"], "line": v["line"], "body": v["draft_comment"]}
                for v in said
            ],
        )
        monkeypatch.setattr(
            post,
            "load_deferred",
            lambda n, f: [dict(v, file_hash="h") for v in cache["findings"].values()],
        )

        def write(n, sha, f, add=(), remove=()):
            for v in add:
                cache["findings"][post.finding_key(v)] = v
            for key in remove:
                cache["findings"].pop(key, None)

        monkeypatch.setattr(post, "write_deferred", write)

        def post_batch(repo, n, vs, sha, event="COMMENT"):
            said.extend(vs)
            return "url", len(vs)

        monkeypatch.setattr(post, "post_batch_review", post_batch)

        def go(violations):
            return post.process_pr(
                dict(self.PR, violations=violations), "o/r", "bot", True
            )

        return cache, said, go

    def test_a_nit_is_posted_in_one_round_and_never_again(self, rounds):
        cache, said, go = rounds
        nit = finding(9, "low")
        go(mediums() + [nit])
        assert len(cache["findings"]) == 1 and len(said) == 3
        go([])
        assert [v["line"] for v in said].count(9) == 1 and cache["findings"] == {}
        go([])
        go([])
        assert [v["line"] for v in said].count(9) == 1

    def test_a_nit_found_again_after_it_was_said_is_not_said_twice(self, rounds):
        cache, said, go = rounds
        nit = finding(9, "low")
        go(mediums() + [nit])
        go([])
        go(mediums(1) + [dict(nit)])
        assert [v["line"] for v in said].count(9) == 1


class TestDedupIgnoresBoilerplate:
    def comment(self, text):
        return {
            "path": "a.cc",
            "line": 1,
            "body": f"**Severity: Medium**\n\n{text} ([rule](https://github.com/o/r/blob/master/docs/rules/1.md))",
        }

    def nit(self, text):
        return {
            "file": "a.cc",
            "line": 9,
            "issue": "",
            "draft_comment": f"**Severity: Low**\n\n{text} ([rule](https://github.com/o/r/blob/master/docs/rules/2.md))",
        }

    def test_a_link_and_a_label_alone_do_not_make_a_repeat(self, post):
        kept = post.deduplicate_violations(
            [self.nit("Inherit from the self deleting base")],
            [self.comment("Mark the constructor explicit")],
        )
        assert len(kept) == 1

    def test_the_same_words_still_make_a_repeat(self, post):
        kept = post.deduplicate_violations(
            [self.nit("Mark the constructor explicit")],
            [self.comment("Mark the constructor explicit")],
        )
        assert kept == []
