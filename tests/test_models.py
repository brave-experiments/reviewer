"""The model each config runs its scheduled sessions on.

`make setup` asks for it (scripts/lib/models.sh) and stores it per config:
reviewer.claudeModel for the claude agent, reviewer.bravebotModel for bravebot. So a
second reviewer account in the same checkout can run on a different model, and the
crontab block each one installs says which.
"""

import json
import os
import subprocess

import pytest
import test_scripts
from test_instances import _bash, _write_instance

Schedules = test_scripts.TestProjectSchedules


def _models(bot, snippet, stdin="", **env):
    """Run a snippet with scripts/lib/models.sh sourced, feeding it stdin."""
    full_env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
    full_env.update(env)
    return subprocess.run(
        ["bash", "-c", f'source "{bot}/scripts/lib/models.sh" && {snippet}'],
        input=stdin,
        capture_output=True,
        text=True,
        env=full_env,
    )


def _pick(bot, agent, answers, current=""):
    """What bot_pick_model leaves in $picked, for the typed answers (one per line)."""
    result = _models(
        bot,
        f'bot_pick_model picked {agent} "{current}" >/dev/null && printf "%s" "$picked"',
        stdin="".join(f"{a}\n" for a in answers),
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture
def bot(tmp_dir):
    return Schedules._bot_dir(tmp_dir, "default")


class TestModelNames:
    @pytest.mark.parametrize(
        "name",
        ["sonnet", "gpt-5.1", "openai/gpt-5-mini", "chatgpt/gpt-5", "ollama/qwen3:30b"],
    )
    def test_real_model_names_are_usable(self, bot, name):
        assert _models(bot, 'bot_model_name_ok "$NAME"', NAME=name).returncode == 0

    @pytest.mark.parametrize(
        "name", ["", "a b", "a;b", "$(x)", "`x`", "a|b", "-x", "a&b", "a\tb", "a'b"]
    )
    def test_anything_a_shell_or_a_cron_line_would_read_is_not(self, bot, name):
        assert _models(bot, 'bot_model_name_ok "$NAME"', NAME=name).returncode


class TestThePicker:
    def test_claude_offers_its_aliases_and_defaults_to_sonnet(self, bot):
        assert _pick(bot, "claude", [""]) == "sonnet"
        assert _pick(bot, "claude", ["2"]) == "opus"
        assert _pick(bot, "claude", ["3"]) == "haiku"

    def test_claude_takes_a_typed_name(self, bot):
        assert _pick(bot, "claude", ["4", "claude-opus-4-1"]) == "claude-opus-4-1"

    def test_the_current_model_is_the_default(self, bot):
        assert _pick(bot, "claude", [""], current="opus") == "opus"

    def test_a_current_model_off_the_list_is_kept_on_enter(self, bot):
        assert _pick(bot, "claude", [""], current="my-model") == "my-model"
        assert _pick(bot, "bravebot", [""], current="openai/gpt-5") == "openai/gpt-5"

    def test_bravebot_defaults_to_naming_no_model(self, bot):
        assert _pick(bot, "bravebot", [""]) == ""

    def test_bravebot_can_use_an_openai_model(self, bot):
        assert _pick(bot, "bravebot", ["2", "gpt-5-mini"]) == "openai/gpt-5-mini"

    def test_an_openai_prefix_typed_twice_is_not_doubled(self, bot):
        assert _pick(bot, "bravebot", ["2", "openai/gpt-5"]) == "openai/gpt-5"

    def test_bravebot_can_use_a_chatgpt_sign_in_model(self, bot):
        assert _pick(bot, "bravebot", ["3", "gpt-5"]) == "chatgpt/gpt-5"

    def test_bravebot_takes_another_service_as_typed(self, bot):
        assert _pick(bot, "bravebot", ["4", "ollama/qwen3:30b"]) == "ollama/qwen3:30b"

    def test_a_bad_choice_or_name_is_asked_again(self, bot):
        assert _pick(bot, "claude", ["9", "x", "4", "a b", "a;b", "good"]) == "good"

    def test_the_openai_key_lists_models_and_a_number_picks_one(self, bot, tmp_dir):
        """A curl on PATH stands in for api.openai.com; the key never reaches argv."""
        fake = os.path.join(tmp_dir, "fake-bin")
        os.makedirs(fake)
        curl = os.path.join(fake, "curl")
        with open(curl, "w") as f:
            f.write(
                "#!/bin/bash\n"
                'cat > "$(dirname "$0")/stdin"\n'
                'echo \'{"data":[{"id":"gpt-5"},{"id":"text-embedding-3-small"},'
                '{"id":"gpt-4o-mini-tts"},{"id":"o3"},{"id":"whisper-1"}]}\'\n'
            )
        os.chmod(curl, 0o755)
        result = _models(
            bot,
            'bot_pick_model picked bravebot "" && echo "PICKED=$picked"',
            stdin="2\n2\n",
            OPENAI_API_KEY="sk-test-key",
            PATH=f"{fake}:{os.environ['PATH']}",
        )
        assert result.returncode == 0, result.stderr
        # The listing is gpt-5 then o3; the embedding, tts and whisper ids are gone.
        assert "1) gpt-5" in result.stdout and "2) o3" in result.stdout
        assert "text-embedding" not in result.stdout
        assert "mini-tts" not in result.stdout and "whisper" not in result.stdout
        assert "PICKED=openai/o3" in result.stdout
        with open(os.path.join(fake, "stdin")) as f:
            assert "sk-test-key" in f.read()

    def test_with_no_key_it_says_so_and_takes_a_typed_id(self, bot):
        result = _models(
            bot,
            'bot_pick_model picked bravebot "" && echo "PICKED=$picked"',
            stdin="2\ngpt-5\n",
        )
        assert "OPENAI_API_KEY" in result.stdout
        assert "PICKED=openai/gpt-5" in result.stdout

    def test_it_never_runs_a_typed_name(self, bot, tmp_dir):
        marker = os.path.join(tmp_dir, "ran")
        _pick(bot, "claude", ["4", f"x;touch {marker}", "x"])
        assert not os.path.exists(marker)


class TestPerConfigModel:
    @staticmethod
    def _reviewer(bot, name, **keys):
        path = os.path.join(bot, f"config.{name}.json" if name else "config.json")
        with open(path) as f:
            config = json.load(f)
        config["reviewer"].update(keys)
        with open(path, "w") as f:
            json.dump(config, f)

    def _value(self, bot, var, instance="", **env):
        result = _bash(bot, f'printf %s "${var}"', BOT_INSTANCE=instance, **env)
        assert result.returncode == 0, result.stderr
        return result.stdout

    def test_claude_runs_on_sonnet_when_nothing_is_set(self, bot):
        assert self._value(bot, "BOT_REVIEW_MODEL") == "sonnet"

    def test_the_configs_claude_model_is_used(self, bot):
        self._reviewer(bot, "", claudeModel="opus")
        assert self._value(bot, "BOT_REVIEW_MODEL") == "opus"

    def test_the_environment_still_outranks_the_config(self, bot):
        self._reviewer(bot, "", claudeModel="opus")
        assert self._value(bot, "BOT_REVIEW_MODEL", BOT_REVIEW_MODEL="haiku") == "haiku"

    def test_two_instances_carry_two_models(self, bot):
        _write_instance(bot, "second", username="second-bot")
        self._reviewer(bot, "", claudeModel="opus")
        self._reviewer(bot, "second", agent="bravebot", bravebotModel="openai/gpt-5")
        assert self._value(bot, "BOT_REVIEW_MODEL") == "opus"
        assert self._value(bot, "REVIEWER_BRAVEBOT_MODEL", "second") == "openai/gpt-5"
        assert self._value(bot, "REVIEWER_AGENT", "second") == "bravebot"

    @pytest.mark.parametrize("key", ["claudeModel", "bravebotModel"])
    @pytest.mark.parametrize("name", ["a b", "x;rm -rf ~", "$(id)"])
    def test_a_model_that_is_not_a_model_name_stops_the_job(self, bot, key, name):
        self._reviewer(bot, "", **{key: name})
        result = _bash(bot, "echo ran")
        assert result.returncode != 0
        assert "ran" not in result.stdout
        assert "not a usable model name" in result.stderr


class TestCronCarriesTheModel:
    def _blocks(self, tmp_dir):
        bot = Schedules._bot_dir(tmp_dir, "brave-core")
        _write_instance(bot, "second", username="second-bot")
        TestPerConfigModel._reviewer(bot, "", claudeModel="opus")
        TestPerConfigModel._reviewer(bot, "second", claudeModel="haiku")
        result = subprocess.run(
            [os.path.join(bot, "scripts", "sync-schedules.sh"), "--print"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        default, named = result.stdout.split("# === reviewer (brave-core@second")
        return default, named

    def test_each_instances_sweeps_name_its_own_model(self, tmp_dir):
        default, named = self._blocks(tmp_dir)
        for block, model in ((default, "opus"), (named, "haiku")):
            sweeps = [
                line for line in Schedules._jobs(block) if "review-session.sh" in line
            ]
            assert sweeps
            for line in sweeps:
                assert f"review-session.sh --model {model} -- " in line, line

    def test_the_default_model_leaves_the_crontab_as_it_was(self, tmp_dir):
        bot = Schedules._bot_dir(tmp_dir, "brave-core")
        result = subprocess.run(
            [os.path.join(bot, "scripts", "sync-schedules.sh"), "--print"],
            capture_output=True,
            text=True,
        )
        assert "review-session.sh --model sonnet -- " in result.stdout


class TestSetupAsksForTheModel:
    SETUP = os.path.join(os.path.dirname(__file__), os.pardir, "scripts", "setup.sh")

    def test_the_wizard_has_a_model_step_that_stores_the_agents_own_key(self):
        with open(self.SETUP) as f:
            source = f.read()
        assert "bot_pick_model CFG_MODEL_VALUE bravebot" in source
        assert "bot_pick_model CFG_MODEL_VALUE claude" in source
        assert "CFG_MODEL_KEY=bravebotModel" in source
        assert "CFG_MODEL_KEY=claudeModel" in source
        # The other agent's model is carried forward, not reset.
        assert "**existing_reviewer," in source
