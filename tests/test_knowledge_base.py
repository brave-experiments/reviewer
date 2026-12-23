"""The knowledge base rules of a Brave checkout, as the detect passes get them."""

import json
import os
import sys

import pytest
from conftest import SKILLS_DIR, _load_module

SKILL_DIR = os.path.join(SKILLS_DIR, "review-prs")
BRAVE_URL = "https://github.com/brave/brave-core/blob/master/docs/knowledge_base/rules"
CHROMIUM_URL = (
    "https://chromium.googlesource.com/chromium/src/+/main/agents/knowledge_base/rules"
)


@pytest.fixture(scope="module")
def prep():
    return _load_module("prepare_review", os.path.join(SKILL_DIR, "prepare-review.py"))


@pytest.fixture(scope="module")
def kb(prep):
    import lib.knowledge_base

    return lib.knowledge_base


@pytest.fixture(scope="module")
def sel():
    return _load_module(
        "select_candidates", os.path.join(SKILL_DIR, "select-candidates.py")
    )


@pytest.fixture(scope="module")
def collect():
    return _load_module(
        "collect_results", os.path.join(SKILL_DIR, "collect-results.py")
    )


def matcher_entry(tmp_path, name, url, files, targeted=True, severity="should_fix"):
    rule = tmp_path / f"{name.replace('/', '_')}.md"
    rule.write_text(f"---\nname: {name}\n---\n**Rule.** Do the {name} thing.\n")
    return {
        "name": name,
        "severity": severity,
        "rubric": "design",
        "description": "",
        "file": str(rule),
        "url": url,
        "summary": f"Do the {name} thing.",
        "targeted": targeted,
        "files": files,
    }


@pytest.fixture
def checkout(tmp_path, kb, monkeypatch):
    """A checkout with a matcher that prints what `matches.json` holds."""
    repo = tmp_path / "brave"
    script = repo / kb.MATCHER
    script.parent.mkdir(parents=True)
    script.write_text(
        "import json, sys\n"
        "assert sys.argv[1:4] == ['match', '-', '--head'], sys.argv\n"
        "sys.stdin.read()\n"
        f"print(open({str(tmp_path / 'matches.json')!r}).read())\n"
    )
    (repo / kb.BRAVE_RULES).mkdir(parents=True)
    monkeypatch.setattr(kb, "_vpython", lambda target: sys.executable)
    return repo


def matches(tmp_path, *entries):
    (tmp_path / "matches.json").write_text(json.dumps(list(entries)))


class TestMatch:
    def test_a_checkout_without_a_knowledge_base_has_no_rules(self, kb, tmp_path):
        assert kb.match("diff", "abc", str(tmp_path), ["a.cc"]) == []

    def test_rules_are_cut_to_the_changed_files(self, kb, checkout, tmp_path):
        matches(
            tmp_path,
            matcher_entry(
                tmp_path,
                "brave/a",
                f"{BRAVE_URL}/a.md",
                {"a.cc": ["+x"], "old.cc": ["+y"]},
            ),
            matcher_entry(tmp_path, "brave/b", f"{BRAVE_URL}/b.md", {"old.cc": ["+y"]}),
            matcher_entry(tmp_path, "brave/c", f"{BRAVE_URL}/c.md", {}),
        )
        rules = kb.match("diff", "abc", str(checkout), ["a.cc"])
        assert [(r["name"], list(r["files"])) for r in rules] == [
            ("brave/a", ["a.cc"]),
            ("brave/c", []),
        ]
        assert "**Rule.**" in rules[0]["text"]

    def test_language_wide_rules_matched_by_path_alone_are_left_out(
        self, kb, checkout, tmp_path
    ):
        matches(
            tmp_path,
            matcher_entry(
                tmp_path,
                "general/cxx/naming",
                f"{CHROMIUM_URL}/n.md",
                {"a.cc": ["+x"]},
                targeted=False,
            ),
            matcher_entry(
                tmp_path,
                "general/cxx/raw-ptr",
                f"{CHROMIUM_URL}/r.md",
                {"a.cc": ["+x"]},
            ),
        )
        rules = kb.match("diff", "abc", str(checkout), ["a.cc"])
        assert [r["name"] for r in rules] == ["general/cxx/raw-ptr"]

    def test_a_failing_matcher_leaves_the_review_without_rules(
        self, kb, checkout, tmp_path
    ):
        (tmp_path / "matches.json").write_text("not json")
        logged = []
        assert kb.match("diff", "abc", str(checkout), ["a.cc"], logged.append) == []
        assert "knowledge base skipped" in logged[0]


class TestChunk:
    def rules(self, tmp_path, n, files):
        return [
            dict(
                matcher_entry(tmp_path, f"brave/r{i}", f"{BRAVE_URL}/r{i}.md", files),
                text=f"rule {i}",
            )
            for i in range(n)
        ]

    def test_rules_are_grouped_and_listed_with_their_url_and_files(
        self, kb, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(kb, "CHUNK_RULES", 2)
        chunks = kb.chunk(self.rules(tmp_path, 3, {"a.cc": ["+x", "+y"]}))
        assert [
            (c["chunk_index"], c["total_chunks"], c["rule_count"]) for c in chunks
        ] == [
            (0, 2, 2),
            (1, 2, 1),
        ]
        assert chunks[0]["headings"] == ["brave/r0", "brave/r1"]
        assert chunks[0]["files"] == ["a.cc"] and not chunks[0]["whole_change"]
        assert f"URL: {BRAVE_URL}/r0.md" in chunks[0]["content"]
        assert "a.cc (2 lines)" in chunks[0]["content"]

    def test_a_rule_for_the_whole_change_has_the_whole_change_in_scope(
        self, kb, tmp_path
    ):
        [chunk] = kb.chunk(self.rules(tmp_path, 1, {}))
        assert chunk["whole_change"]
        assert "the change as a whole" in chunk["content"]

    def test_a_chunk_stops_at_its_character_budget(self, kb, tmp_path, monkeypatch):
        monkeypatch.setattr(kb, "CHUNK_CHARS", 10)
        assert len(kb.chunk(self.rules(tmp_path, 3, {"a.cc": ["+x"]}))) == 3

    def test_no_rules_make_no_chunks(self, kb):
        assert kb.chunk([]) == []


class TestPrompt:
    def test_a_knowledge_base_chunk_is_cited_by_its_url(self, kb, prep, tmp_path):
        [chunk] = kb.chunk(
            [
                dict(
                    matcher_entry(
                        tmp_path, "brave/a", f"{BRAVE_URL}/a.md", {"a.cc": ["+x"]}
                    ),
                    text="the rule",
                )
            ]
        )
        ctx = {"number": 1, "title": "t", "base_ref": "main", "guidance": ""}
        prompt = prep.build_detect_prompt(
            ctx, chunk, "diff", [], {}, "/tmp/out.json", "knowledge-base_0"
        )
        assert "knowledge base rules to check (chunk 1 of 1)" in prompt
        assert "Knowledge base link requirement" in prompt
        assert "best practice link requirement" not in prompt.lower()
        assert "<a id=" not in prompt
        assert f"URL: {BRAVE_URL}/a.md" in prompt


class TestSelect:
    URL = f"{BRAVE_URL}/a.md"

    def finding(self, link):
        return {
            "file": "a.cc",
            "line": 3,
            "severity": "medium",
            "rule": "a",
            "rule_link": link,
            "issue": "i",
            "draft_comment": "c",
        }

    def pr(self, kb, tmp_path):
        path = tmp_path / "kb.json"
        kb.save(
            [
                {
                    "url": self.URL,
                    "name": "brave/a",
                    "summary": "s",
                    "text": "the rule",
                }
            ],
            str(path),
        )
        return {"knowledge_base_file": str(path), "hasApproval": False}

    def test_a_knowledge_base_rule_is_a_known_rule(self, kb, sel, tmp_path):
        pr = self.pr(kb, tmp_path)
        assert sel.rule_text(self.URL, "", kb.load(pr["knowledge_base_file"])) == (
            "the rule"
        )
        kept = sel.select(pr, [self.finding(self.URL)], [], "")
        assert [v["rule_link"] for v in kept] == [self.URL]

    def test_an_invented_url_is_dropped(self, kb, sel, tmp_path):
        pr = self.pr(kb, tmp_path)
        assert sel.select(pr, [self.finding(f"{BRAVE_URL}/made-up.md")], [], "") == []

    def test_a_pr_with_no_knowledge_base_drops_its_urls(self, sel):
        assert (
            sel.select({"hasApproval": False}, [self.finding(self.URL)], [], "") == []
        )


class TestSummary:
    def test_knowledge_base_rules_are_counted_apart_from_best_practices(
        self, collect, tmp_path
    ):
        results = tmp_path / "r.json"
        results.write_text("{}")
        pr = {
            "files_total": 1,
            "subagent_prompts": [
                {
                    "kind": "rules",
                    "doc": doc,
                    "chunk_index": 0,
                    "rule_count": n,
                    "results_file": str(results),
                }
                for doc, n in (("cpp.md", 5), ("knowledge-base", 3))
            ],
        }
        text = collect.describe_checks(pr, [])
        assert "5 rules from this project's best-practice documents (cpp)" in text
        assert "3 review rules that the checkout's knowledge bases" in text
