"""Tests for review-phase.sh, the phases of a /review-prs run that the review
recipe runs as separate steps.

The skill's scripts are stubs that record how they were called, and the agent
binary is a stub that records its environment, so nothing reaches GitHub or a
model.
"""

import json
import os
import shutil
import subprocess

import pytest

REPO_ROOT = os.path.join(os.path.dirname(__file__), os.pardir)
PHASE = os.path.join("scripts", "review-phase.sh")

_RECORD = (
    "#!/usr/bin/env python3\n"
    "import json, os, sys\n"
    "with open(os.environ['PHASE_RECORD'], 'a') as f:\n"
    "    f.write(json.dumps({'tool': os.path.basename(sys.argv[0]), 'argv': sys.argv[1:]}) + '\\n')\n"
)
_FAKE_AGENT = (
    "#!/bin/bash\n"
    "{\n"
    '  echo "GH_TOKEN=${GH_TOKEN-unset}"\n'
    '  echo "GH_CONFIG_DIR=${GH_CONFIG_DIR-unset}"\n'
    '  echo "CLAUDE_CODE_USE_BEDROCK=${CLAUDE_CODE_USE_BEDROCK-unset}"\n'
    '  echo "AWS_PROFILE=${AWS_PROFILE-unset}"\n'
    '  echo "ANTHROPIC_DEFAULT_SONNET_MODEL=${ANTHROPIC_DEFAULT_SONNET_MODEL-unset}"\n'
    '  echo "ARGS=$*"\n'
    '} > "$PHASE_AGENT_OUT"\n'
    'exit "${PHASE_AGENT_EXIT:-0}"\n'
)


@pytest.fixture
def bot(tmp_dir):
    """A bot directory with the real scripts, a config, a fake agent and fake
    skill scripts that record their arguments."""
    root = os.path.join(tmp_dir, "bot")
    os.makedirs(root)
    shutil.copytree(
        os.path.join(REPO_ROOT, "scripts"),
        os.path.join(root, "scripts"),
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    agent = os.path.join(tmp_dir, "claude")
    with open(agent, "w") as f:
        f.write(_FAKE_AGENT)
    os.chmod(agent, 0o755)
    config = {
        "project": {
            "name": "p",
            "org": "o",
            "prRepository": "o/p",
            "issueRepository": "o/p",
            "defaultBranch": "main",
        },
        "reviewer": {"username": "rev", "claudeBin": agent},
    }
    with open(os.path.join(root, "config.json"), "w") as f:
        json.dump(config, f)
    skill = os.path.join(tmp_dir, "skill")
    os.makedirs(skill)
    for name in ("prepare-review.py", "select-candidates.py", "collect-results.py"):
        path = os.path.join(skill, name)
        with open(path, "w") as f:
            f.write(_RECORD)
        os.chmod(path, 0o755)
    with open(os.path.join(skill, "prepare-review.py"), "a") as f:
        f.write(
            "print(json.dumps({'work_dir': '/w', 'manifest': '/w/manifest.json'}))\n"
        )
    return root


@pytest.fixture
def work_dir(tmp_dir):
    path = os.path.join(tmp_dir, "work")
    os.makedirs(path)
    return path


def _manifest(work_dir, **fields):
    with open(os.path.join(work_dir, "manifest.json"), "w") as f:
        json.dump(fields, f)


def _run(bot, tmp_dir, *args, env=None):
    environment = {
        **os.environ,
        "REVIEW_PRS_SKILL_DIR": os.path.join(tmp_dir, "skill"),
        "PHASE_RECORD": os.path.join(tmp_dir, "record"),
        "PHASE_AGENT_OUT": os.path.join(tmp_dir, "agent-out"),
        **(env or {}),
    }
    return subprocess.run(
        [os.path.join(bot, PHASE), *args],
        capture_output=True,
        text=True,
        env=environment,
    )


def _recorded(tmp_dir):
    with open(os.path.join(tmp_dir, "record")) as f:
        return [json.loads(line) for line in f]


class TestUsage:
    def test_a_phase_is_required(self, bot, tmp_dir):
        assert _run(bot, tmp_dir).returncode == 2

    def test_an_unknown_phase_is_refused(self, bot, tmp_dir, work_dir):
        _manifest(work_dir)
        result = _run(bot, tmp_dir, "post", "--work-dir", work_dir)
        assert result.returncode == 2

    def test_a_phase_needs_a_work_directory_with_a_manifest(
        self, bot, tmp_dir, work_dir
    ):
        result = _run(bot, tmp_dir, "collect", "--work-dir", work_dir)
        assert result.returncode == 2
        assert "manifest.json" in result.stderr

    def test_an_unknown_option_is_refused(self, bot, tmp_dir, work_dir):
        _manifest(work_dir)
        assert _run(bot, tmp_dir, "collect", "--post").returncode == 2


class TestPrepare:
    def test_it_runs_prepare_review_with_the_arguments_and_prints_its_pointer(
        self, bot, tmp_dir
    ):
        result = _run(bot, tmp_dir, "prepare", "--", "#1668", "open", "--auto")
        assert result.returncode == 0
        assert json.loads(result.stdout)["work_dir"] == "/w"
        assert _recorded(tmp_dir) == [
            {"tool": "prepare-review.py", "argv": ["#1668", "open", "--auto"]}
        ]


class TestSelectAndCollect:
    def test_select_runs_select_candidates_on_the_work_directory(
        self, bot, tmp_dir, work_dir
    ):
        _manifest(work_dir)
        result = _run(bot, tmp_dir, "select", "--work-dir", work_dir)
        assert result.returncode == 0
        assert result.stdout == ""
        assert _recorded(tmp_dir) == [
            {"tool": "select-candidates.py", "argv": ["--work-dir", work_dir]}
        ]

    def test_collect_is_auto_when_the_manifest_is(self, bot, tmp_dir, work_dir):
        _manifest(work_dir, auto_mode=True)
        _run(bot, tmp_dir, "collect", "--work-dir", work_dir)
        assert _recorded(tmp_dir) == [
            {
                "tool": "collect-results.py",
                "argv": ["--work-dir", work_dir, "--auto"],
            }
        ]

    def test_collect_is_not_auto_when_the_manifest_is_not(self, bot, tmp_dir, work_dir):
        _manifest(work_dir, auto_mode=False)
        _run(bot, tmp_dir, "collect", "--work-dir", work_dir)
        assert _recorded(tmp_dir)[0]["argv"] == ["--work-dir", work_dir]


class TestCleanup:
    @staticmethod
    def _git(*args, cwd):
        subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            env={
                **os.environ,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )

    def test_it_removes_the_worktrees_the_manifest_names(self, bot, tmp_dir, work_dir):
        target = os.path.join(tmp_dir, "target")
        os.makedirs(target)
        self._git("init", "-q", cwd=target)
        self._git("commit", "-q", "--allow-empty", "-m", "x", cwd=target)
        tree = os.path.join(work_dir, "pr_1", "source")
        self._git("worktree", "add", "-q", "--detach", tree, cwd=target)
        _manifest(
            work_dir,
            target_repo_path=target,
            prs=[{"number": 1, "worktree_path": tree}, {"number": 2}],
        )
        result = _run(bot, tmp_dir, "cleanup", "--work-dir", work_dir)
        assert result.returncode == 0
        assert not os.path.isdir(tree)
        assert "Removed worktree" in result.stderr

    def test_it_succeeds_when_there_is_nothing_to_remove(self, bot, tmp_dir, work_dir):
        _manifest(work_dir, prs=[])
        assert _run(bot, tmp_dir, "cleanup", "--work-dir", work_dir).returncode == 0

    def test_a_worktree_it_cannot_remove_is_a_warning(self, bot, tmp_dir, work_dir):
        tree = os.path.join(work_dir, "pr_1", "source")
        os.makedirs(tree)
        _manifest(
            work_dir,
            target_repo_path=os.path.join(tmp_dir, "not-a-repo"),
            prs=[{"number": 1, "worktree_path": tree}],
        )
        result = _run(bot, tmp_dir, "cleanup", "--work-dir", work_dir)
        assert result.returncode == 0
        assert "WARNING" in result.stderr


class TestSession:
    ENV = {
        "GH_TOKEN": "a-token",
        "GITHUB_TOKEN": "another",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AWS_PROFILE": "sso",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "arn:the-model",
    }

    def _agent_out(self, tmp_dir):
        with open(os.path.join(tmp_dir, "agent-out")) as f:
            return dict(line.rstrip("\n").split("=", 1) for line in f)

    def test_the_agent_has_no_github_credentials(self, bot, tmp_dir, work_dir):
        _manifest(work_dir)
        result = _run(bot, tmp_dir, "session", "--work-dir", work_dir, env=self.ENV)
        assert result.returncode == 0
        seen = self._agent_out(tmp_dir)
        assert seen["GH_TOKEN"] == "unset"
        assert seen["GH_CONFIG_DIR"] not in ("unset", "")

    def test_the_agents_own_environment_reaches_it(self, bot, tmp_dir, work_dir):
        _manifest(work_dir)
        _run(bot, tmp_dir, "session", "--work-dir", work_dir, env=self.ENV)
        seen = self._agent_out(tmp_dir)
        assert seen["CLAUDE_CODE_USE_BEDROCK"] == "1"
        assert seen["AWS_PROFILE"] == "sso"
        assert seen["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "arn:the-model"

    def test_it_reviews_the_work_directory_on_the_given_model(
        self, bot, tmp_dir, work_dir
    ):
        _manifest(work_dir)
        _run(
            bot,
            tmp_dir,
            "session",
            "--model",
            "opus",
            "--work-dir",
            work_dir,
            env=self.ENV,
        )
        args = self._agent_out(tmp_dir)["ARGS"]
        assert f"/review-prs --work-dir {work_dir}" in args
        assert "--model opus" in args
        assert "--permission-mode dontAsk" in args

    def test_the_exit_code_is_the_agents(self, bot, tmp_dir, work_dir):
        _manifest(work_dir)
        result = _run(
            bot,
            tmp_dir,
            "session",
            "--work-dir",
            work_dir,
            env={**self.ENV, "PHASE_AGENT_EXIT": "3"},
        )
        assert result.returncode == 3
        assert "exited 3" in result.stderr
