"""Tests for instances: several configs, with their own accounts and state, in one checkout.

The default instance is config.json with its state in .ignore/, as it always was.
A named one is config.<name>.json with its state in .ignore/instances/<name>/.
The scripts run for real; `crontab` is the fake TestRemoveSchedules puts on PATH.
"""

import json
import os
import subprocess
import sys

import pytest
from test_scripts import TestInstallSchedulesByGroup, TestProjectSchedules
from test_scripts import TestRemoveSchedules as _CronHarness

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), os.pardir))
SCRIPT_DIR = os.path.join(REPO_ROOT, "scripts")

sys.path.insert(0, SCRIPT_DIR)
from lib import load_config  # noqa: E402


def _write_instance(bot, name, username="second-reviewer", offset=None, **extra):
    """config.<name>.json beside the harness's config.json, as setup would."""
    with open(os.path.join(bot, "config.json")) as f:
        config = json.load(f)
    config["reviewer"] = {**config["reviewer"], "username": username}
    if offset is not None:
        config["schedules"] = {"minuteOffset": offset}
    config.update(extra)
    with open(os.path.join(bot, f"config.{name}.json"), "w") as f:
        json.dump(config, f)


def _bash(bot, snippet, **env):
    """Run a snippet with the real instance and config loaders sourced."""
    full_env = {k: v for k, v in os.environ.items() if k != "BOT_CONFIG_FILE"}
    full_env.pop("BOT_INSTANCE", None)
    full_env.update(env)
    return subprocess.run(
        [
            "bash",
            "-c",
            f'source "{bot}/scripts/lib/load-config.sh" && {snippet}',
        ],
        capture_output=True,
        text=True,
        env=full_env,
    )


class TestInstanceNames:
    @pytest.mark.parametrize("name", ["second", "team-a", "a_b", "0x"])
    def test_a_plain_lowercase_name_is_usable(self, name):
        assert load_config.instance_error(name) is None

    @pytest.mark.parametrize(
        "name", ["", "Second", "-a", "a b", "a/b", "../x", "a.json", "a;b"]
    )
    def test_anything_that_could_leave_the_directory_or_the_shell_is_not(self, name):
        assert load_config.instance_error(name)

    @pytest.mark.parametrize("name", ["default", "example", "test"])
    def test_a_word_that_already_means_something_is_reserved(self, name):
        """config.example.json is the template and config.test.json the suite's."""
        assert "reserved" in load_config.instance_error(name)


class TestStateDirectory:
    def test_the_default_instance_keeps_its_state_where_it_always_was(
        self, tmp_dir, monkeypatch
    ):
        monkeypatch.delenv("BOT_INSTANCE", raising=False)
        assert load_config.state_dir(tmp_dir, "") == os.path.join(tmp_dir, ".ignore")
        assert load_config.state_path(
            "review-prs-cache.json", base_dir=tmp_dir
        ) == os.path.join(tmp_dir, ".ignore", "review-prs-cache.json")

    def test_a_named_instance_gets_a_directory_of_its_own(self, tmp_dir):
        assert load_config.state_dir(tmp_dir, "second") == os.path.join(
            tmp_dir, ".ignore", "instances", "second"
        )

    def test_two_instances_never_share_a_cache_file(self, tmp_dir, monkeypatch):
        paths = set()
        for name in ("", "a", "b"):
            if name:
                monkeypatch.setenv("BOT_INSTANCE", name)
            else:
                monkeypatch.delenv("BOT_INSTANCE", raising=False)
            paths.add(load_config.state_path("review-prs-cache.json", base_dir=tmp_dir))
        assert len(paths) == 3

    def test_the_shell_and_python_agree_on_the_directory(self, tmp_dir):
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        _write_instance(bot, "second")
        for name in ("", "second"):
            shell = _bash(bot, 'printf %s "$BOT_STATE_DIR"', BOT_INSTANCE=name)
            assert shell.returncode == 0, shell.stderr
            assert os.path.realpath(shell.stdout) == os.path.realpath(
                load_config.state_dir(bot, name)
            )

    def test_the_git_lock_is_not_scoped(self):
        """Checkouts are shared, so the lock that protects one is too."""
        from lib import repo_lock

        assert repo_lock.lock_path("/some/repo", "/bot").startswith(
            os.path.join("/bot", ".ignore", ".git-")
        )


class TestLoadingAConfig:
    def test_an_instance_reads_its_own_file_and_account(self, tmp_dir):
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        _write_instance(bot, "second", username="the-other-bot")
        default = _bash(bot, 'printf %s "$(bot_config .reviewer.username)"')
        named = _bash(
            bot, 'printf %s "$(bot_config .reviewer.username)"', BOT_INSTANCE="second"
        )
        assert default.stdout == "test-reviewer"
        assert named.stdout == "the-other-bot"

    def test_a_missing_instance_stops_rather_than_run_as_another_config(self, tmp_dir):
        """A typo must not quietly act as the default account."""
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        result = _bash(bot, "echo ran", BOT_INSTANCE="typo")
        assert result.returncode != 0
        assert "ran" not in result.stdout
        assert "config.typo.json" in result.stderr

    def test_a_bad_name_stops(self, tmp_dir):
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        result = _bash(bot, "echo ran", BOT_INSTANCE="../etc")
        assert result.returncode != 0
        assert "not a valid instance name" in result.stderr

    def test_python_stops_on_a_missing_instance_too(self, tmp_dir, monkeypatch):
        monkeypatch.delenv("BOT_CONFIG_FILE", raising=False)
        monkeypatch.setenv("BOT_INSTANCE", "no-such-instance")
        with pytest.raises(SystemExit):
            load_config.load_config()


class TestInstanceCron:
    def _run(self, tmp_dir, crontab, *args, script="sync-schedules.sh", **kw):
        return _CronHarness()._run(tmp_dir, crontab, *args, script=script, **kw)

    def _with_second(self, tmp_dir, **kw):
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        _write_instance(bot, "second", **kw)
        return bot

    def test_one_config_installs_exactly_what_it_always_did(self, tmp_dir):
        _, after = self._run(tmp_dir, None)
        assert "# === reviewer (brave-core:review) scheduled jobs ===" in after
        assert "BOT_INSTANCE" not in after

    def test_several_configs_each_get_a_block(self, tmp_dir):
        self._with_second(tmp_dir)
        _, after = self._run(tmp_dir, None)
        assert "# === reviewer (brave-core:review) scheduled jobs ===" in after
        assert "# === reviewer (brave-core@second:review) scheduled jobs ===" in after
        assert "# === end reviewer (brave-core@second:review) ===" in after

    def test_only_the_named_instances_lines_export_it(self, tmp_dir):
        self._with_second(tmp_dir)
        _, after = self._run(tmp_dir, None)
        default_block, named_block = after.split("# === reviewer (brave-core@second")
        assert "BOT_INSTANCE" not in default_block
        jobs = [ln for ln in named_block.splitlines() if "review-" in ln and "&&" in ln]
        assert jobs
        for job in jobs:
            assert "export BOT_INSTANCE=second && source .envrc" in job, job

    def test_installing_one_instance_leaves_the_other_alone(self, tmp_dir):
        self._with_second(tmp_dir)
        _, both = self._run(tmp_dir, None)
        theirs = both.replace("reviewer (brave-core@second", "reviewer (kept@second")
        _, after = self._run(tmp_dir, theirs.rstrip("\n"), "--instance", "default")
        assert "(kept@second:review)" in after
        assert after.count("(brave-core:review) scheduled jobs") == 1

    def test_removing_one_instance_leaves_the_other(self, tmp_dir):
        self._with_second(tmp_dir)
        _, both = self._run(tmp_dir, None)
        _, after = self._run(
            tmp_dir,
            both.rstrip("\n"),
            "--instance",
            "second",
            script="remove-schedules.sh",
        )
        assert "(brave-core@second:review)" not in after
        assert "(brave-core:review) scheduled jobs" in after

    def test_removing_with_no_instance_removes_every_block(self, tmp_dir):
        self._with_second(tmp_dir)
        _, both = self._run(tmp_dir, None)
        _, after = self._run(
            tmp_dir,
            "0 4 * * * backup\n" + both.rstrip("\n"),
            script="remove-schedules.sh",
        )
        assert after.strip() == "0 4 * * * backup"

    def test_a_named_instance_that_does_not_exist_installs_nothing(self, tmp_dir):
        err, after = self._run(tmp_dir, None, "--instance", "nope", returncode=1)
        assert "config.nope.json" in err
        assert after is None

    def test_the_minute_offset_moves_only_the_minutes(self, tmp_dir):
        self._with_second(tmp_dir, offset=7)
        _, after = self._run(tmp_dir, None)
        default_block, named_block = after.split("# === reviewer (brave-core@second")

        def poll_minutes(block):
            (job,) = [ln for ln in block.splitlines() if "review-requested.sh" in ln]
            return job.split()[0], job.split()[1:5]

        base, rest = poll_minutes(default_block)
        moved, moved_rest = poll_minutes(named_block)
        assert rest == moved_rest
        assert [int(m) for m in moved.split(",")] == [
            (int(m) + 7) % 60 for m in base.split(",")
        ]

    def test_no_offset_leaves_the_schedule_as_the_profile_wrote_it(self, tmp_dir):
        self._with_second(tmp_dir)
        _, after = self._run(tmp_dir, None)
        default_block, named_block = after.split("# === reviewer (brave-core@second")
        times = lambda block: sorted(  # noqa: E731
            ln.split()[0] for ln in block.splitlines() if "review-" in ln and "&&" in ln
        )
        assert times(default_block) == times(named_block)

    @pytest.mark.parametrize(
        "profile", ["brave-core", "bravebot", "default", "brave-dev-loop"]
    )
    def test_review_slots_are_per_instance_and_shared_by_review_jobs(
        self, tmp_dir, profile
    ):
        bot = TestProjectSchedules._bot_dir(tmp_dir, profile)
        _write_instance(bot, "second", schedules={"reviewSlots": 10})
        result = subprocess.run(
            [os.path.join(bot, "scripts", "sync-schedules.sh"), "--print"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        first, second = result.stdout.split(f"# === reviewer ({profile}@second:")
        with_poll = profile in ("brave-core", "bravebot")
        for block, slots in ((first, "3" if with_poll else None), (second, "10")):
            jobs = [
                line
                for line in block.splitlines()
                if "with-lock.sh review-prs " in line
            ]
            assert jobs
            assert any("review-session.sh" in line for line in jobs)
            assert any("review-requested.sh" in line for line in jobs) == with_poll
            for job in jobs:
                if slots:
                    assert f"--slots {slots} " in job
                else:
                    assert "--slots" not in job
            (request,) = TestProjectSchedules._request_jobs(block)
            assert "--slots" not in request

    @pytest.mark.parametrize("value", [0, 101, 1.5, True, "10", "10; echo bad"])
    def test_invalid_review_slots_are_not_installed(self, tmp_dir, value):
        self._with_second(tmp_dir, schedules={"reviewSlots": value})
        err, after = self._run(tmp_dir, None, "--instance", "second", returncode=1)
        assert "schedules.reviewSlots must be an integer" in err
        assert after is None

    def test_view_schedules_shows_every_config(self, tmp_dir):
        bot = self._with_second(tmp_dir)
        out = subprocess.run(
            [os.path.join(bot, "scripts", "view-schedules.sh")],
            capture_output=True,
            text=True,
        )
        assert out.returncode == 0, out.stderr
        assert "brave-core@second" in out.stdout

    def test_harness_helper_is_the_one_the_other_tests_use(self):
        assert TestInstallSchedulesByGroup and _CronHarness


class TestInstanceRequestReviews:
    """Two reviewer accounts on one repository each have to be asked for a review by
    name, so with more than one config every instance runs the five-minute request
    job for itself, whatever its profile says."""

    @staticmethod
    def _blocks(tmp_dir, profile, names=("second",), config=None, offset=None):
        bot = TestProjectSchedules._bot_dir(tmp_dir, profile)
        for name in names:
            _write_instance(bot, name, username=f"{name}-bot", offset=offset)
        if config is not None:
            # After the instances are written, so only config.json gets it.
            path = os.path.join(bot, "config.json")
            with open(path) as f:
                loaded = json.load(f)
            loaded["schedules"] = config
            with open(path, "w") as f:
                json.dump(loaded, f)
        result = subprocess.run(
            [os.path.join(bot, "scripts", "sync-schedules.sh"), "--print"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        blocks = {}
        current = None
        for line in result.stdout.splitlines():
            if line.startswith("# === reviewer (") and "scheduled jobs" in line:
                current = line.split("(")[1].split(":")[0]
                blocks[current] = []
            elif current:
                blocks[current].append(line)
        return {k: "\n".join(v) for k, v in blocks.items()}

    @pytest.mark.parametrize("profile", ["default", "brave-dev-loop"])
    def test_a_profile_that_never_asked_requests_once_there_are_two_configs(
        self, tmp_dir, profile
    ):
        blocks = self._blocks(tmp_dir, profile)
        assert set(blocks) == {profile, f"{profile}@second"}
        for block in blocks.values():
            (job,) = TestProjectSchedules._request_jobs(block)
            minutes = [int(m) for m in job.split()[0].split(",")]
            assert len(minutes) == 12
            assert all(b - a == 5 for a, b in zip(minutes, minutes[1:]))

    def test_each_instance_requests_as_its_own_account(self, tmp_dir):
        blocks = self._blocks(tmp_dir, "default")
        (default_job,) = TestProjectSchedules._request_jobs(blocks["default"])
        (second_job,) = TestProjectSchedules._request_jobs(blocks["default@second"])
        assert "BOT_INSTANCE" not in default_job
        assert "export BOT_INSTANCE=second && source .envrc" in second_job
        assert "./scripts/as-reviewer.sh -- " in second_job

    def test_a_single_config_requests_nothing_unless_asked(self, tmp_dir):
        blocks = self._blocks(tmp_dir, "default", names=())
        assert TestProjectSchedules._request_jobs(blocks["default"]) == []

    def test_a_single_config_can_ask_for_it(self, tmp_dir):
        blocks = self._blocks(
            tmp_dir, "default", names=(), config={"requestReviews": True}
        )
        assert len(TestProjectSchedules._request_jobs(blocks["default"])) == 1

    def test_one_config_can_opt_out_of_the_several_config_default(self, tmp_dir):
        blocks = self._blocks(tmp_dir, "default", config={"requestReviews": False})
        assert TestProjectSchedules._request_jobs(blocks["default"]) == []
        assert len(TestProjectSchedules._request_jobs(blocks["default@second"])) == 1

    def test_the_config_outranks_a_profile_that_asks(self, tmp_dir):
        blocks = self._blocks(
            tmp_dir, "brave-core", names=(), config={"requestReviews": False}
        )
        assert TestProjectSchedules._request_jobs(blocks["brave-core"]) == []

    @pytest.mark.parametrize("value", ["true", 1, None])
    def test_only_a_json_boolean_in_the_config_counts(self, tmp_dir, value):
        blocks = self._blocks(
            tmp_dir, "default", names=(), config={"requestReviews": value}
        )
        assert TestProjectSchedules._request_jobs(blocks["default"]) == []

    def test_the_instances_do_not_poll_on_the_same_minutes(self, tmp_dir):
        blocks = self._blocks(tmp_dir, "default", offset=2)
        (a,) = TestProjectSchedules._request_jobs(blocks["default"])
        (b,) = TestProjectSchedules._request_jobs(blocks["default@second"])
        assert not set(a.split()[0].split(",")) & set(b.split()[0].split(","))


class TestWorktreeOnly:
    def test_a_named_instance_does_not_reset_the_shared_checkout(self, tmp_dir):
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        _write_instance(bot, "second")
        result = subprocess.run(
            [os.path.join(bot, "scripts", "sync-target-repo.sh")],
            capture_output=True,
            text=True,
            env={**os.environ, "BOT_INSTANCE": "second"},
        )
        assert result.returncode == 0, result.stderr
        assert "worktrees only" in result.stdout

    def test_an_instance_keeps_its_worktrees_apart_from_the_defaults(self):
        with open(
            os.path.join(
                REPO_ROOT, "agents", "skills", "review-prs", "prepare-review.py"
            )
        ) as f:
            source = f.read()
        assert '"/var/tmp/review-prs", "instances", named' in source
        assert 'elif auto_mode or os.environ.get("BOT_INSTANCE")' in source


class TestInstanceLocks:
    def test_a_job_lock_lives_in_the_instances_state_directory(self, tmp_dir):
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        for name in ("", "second"):
            env = {k: v for k, v in os.environ.items() if k != "BOT_INSTANCE"}
            if name:
                env["BOT_INSTANCE"] = name
            result = subprocess.run(
                [os.path.join(bot, "scripts", "with-lock.sh"), "job", "--", "true"],
                capture_output=True,
                text=True,
                env=env,
            )
            assert result.returncode == 0, result.stderr
        assert os.path.exists(os.path.join(bot, ".ignore", ".job.lock"))
        assert os.path.exists(
            os.path.join(bot, ".ignore", "instances", "second", ".job.lock")
        )

    def test_a_held_lock_in_one_instance_does_not_block_the_other(self, tmp_dir):
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        lock = os.path.join(bot, "scripts", "with-lock.sh")

        def echo_ran(instance):
            env = {k: v for k, v in os.environ.items() if k != "BOT_INSTANCE"}
            if instance:
                env["BOT_INSTANCE"] = instance
            return subprocess.run(
                [lock, "job", "--", "echo", "ran"],
                capture_output=True,
                text=True,
                env=env,
            )

        holder = subprocess.Popen(
            [lock, "job", "--", "sleep", "20"],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert "starting" in holder.stdout.readline()
            other = echo_ran("second")
            assert "ran" in other.stdout and "already running" not in other.stdout
            assert "already running" in echo_ran("").stdout
        finally:
            holder.kill()
            holder.wait()


class TestSetupFlags:
    def test_a_bad_instance_name_is_refused_before_anything_is_written(self, tmp_dir):
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        result = subprocess.run(
            [os.path.join(bot, "scripts", "setup.sh"), "--instance", "Bad Name"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        assert result.returncode != 0
        assert "not a valid instance name" in result.stderr
        assert not os.path.exists(os.path.join(bot, "config.Bad Name.json"))

    def test_with_no_terminal_a_missing_instance_config_is_an_error(self, tmp_dir):
        bot = TestProjectSchedules._bot_dir(tmp_dir, "brave-core")
        result = subprocess.run(
            [os.path.join(bot, "scripts", "setup.sh"), "--instance", "second"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        assert result.returncode != 0
        assert "config.second.json" in result.stdout
        assert not os.path.exists(os.path.join(bot, "config.second.json"))

    def test_make_init_is_setup(self):
        with open(os.path.join(REPO_ROOT, "Makefile")) as f:
            assert "setup init:" in f.read()

    @staticmethod
    def _setup_source():
        with open(os.path.join(REPO_ROOT, "scripts", "setup.sh")) as f:
            return f.read()

    def test_every_reviewer_login_keeps_its_token_in_its_own_directory(self):
        # Without --insecure-storage gh uses the system keyring, shared by every
        # GH_CONFIG_DIR: a second reviewer's login replaces the first one's token.
        logins = [
            line
            for line in self._setup_source().splitlines()
            if "gh auth login" in line or "reviewer_gh auth login" in line
        ]
        assert logins
        for line in logins:
            assert "--insecure-storage" in line, line

    def test_an_empty_directory_is_not_taken_for_a_login(self):
        # `gh auth token` falls back to the shared keyring, so it answers for a
        # directory that holds no login; `gh auth status` does not.
        assert "reviewer_gh auth status" in self._setup_source()

    def test_a_named_config_of_the_same_org_starts_from_the_default_members(self):
        source = self._setup_source()
        assert 'cp "$DEFAULT_MEMBERS_FILE" "$ORG_MEMBERS_FILE"' in source
        assert '"$DEFAULT_ORG" = "$BOT_ORG"' in source

    def test_the_docs_give_the_insecure_storage_login(self):
        with open(os.path.join(REPO_ROOT, "docs", "reviewer-account.md")) as f:
            assert "--skip-ssh-key --insecure-storage" in f.read()
