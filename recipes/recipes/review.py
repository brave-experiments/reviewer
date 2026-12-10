"""Reviews pull requests as the reviewer, in the phases of a /review-prs run.

The run is what review-session.sh runs, as separate steps: prepare-review.py
fetches the PRs and writes the prompts, the agent session reviews them with no
GitHub token, and collect-results.py posts what the validators kept. Only the
last writes to GitHub or advances the reviewed state, and it runs only when the
`post` property is set. Without it the run is a dry run: the validated findings
of each PR are kept in `review-results/` in the workspace, and the summary says
what would have been posted.

The job gives the run the checkout of the reviewer it uses in the environment's
REVIEWER_CHECKOUT, and the agent's own environment: for Bedrock,
CLAUDE_CODE_USE_BEDROCK, AWS_REGION, AWS_PROFILE and the models the `sonnet`
and `opus` aliases name.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import post_process
from PB.recipe_engine import result as result_pb
from PB.recipes.reviewer.review import EnvProperties, InputProperties
from recipe_api import RecipeScriptApi
from recipe_modules.base import depot_tools, env, file, raw_io, step
from recipe_modules.reviewer import reviewer_session
from recipe_test_api import RecipeTestApi

if TYPE_CHECKING:
    from check import Checker

PROPERTIES = InputProperties
ENV_PROPERTIES = EnvProperties

_STATES = ("open", "closed", "all")
_DEFAULT_TIMEOUT = 7200


@dataclass
class DEPS(RecipeScriptApi):
    depot_tools: depot_tools.API
    reviewer_session: reviewer_session.API
    step: step.API


@dataclass
class TEST_DEPS(RecipeTestApi):
    env: env.TEST_API
    file: file.TEST_API
    raw_io: raw_io.TEST_API


def RunSteps(
    api: DEPS, properties: InputProperties, env_properties: EnvProperties
) -> result_pb.RawResult:
    if not env_properties.REVIEWER_CHECKOUT:
        return result_pb.RawResult(
            status=result_pb.INFRA_FAILURE,
            summary_markdown="REVIEWER_CHECKOUT names no reviewer checkout.",
        )
    api.depot_tools.ensure_on_path()
    if not properties.selector or properties.selector.startswith("-"):
        raise api.step.StepFailure(
            "selector must name the PRs to review, as `#1668`, `1d` or `page2`"
        )
    state = properties.state or "open"
    if state not in _STATES:
        raise api.step.StepFailure(f"state must be one of {', '.join(_STATES)}")
    outcome = api.reviewer_session.run(
        Path(env_properties.REVIEWER_CHECKOUT),
        reviewer_session.Review(
            selector=properties.selector,
            state=state,
            full=properties.full,
            reviewer_priority=properties.reviewer_priority,
            max_prs=properties.max_prs,
            model=properties.model,
            instance=properties.instance,
            session_timeout=properties.session_timeout_seconds or _DEFAULT_TIMEOUT,
            post=properties.post,
        ),
    )
    return result_pb.RawResult(status=outcome.status, summary_markdown=outcome.summary)


_CHECKOUT = "/home/reviewer/reviewer"
_WORK_DIR = "/var/tmp/review-prs/review-prs-abc"
_PR = 1668
_AS_REVIEWER = f"{_CHECKOUT}/scripts/as-reviewer.sh"
_PHASE = f"{_CHECKOUT}/scripts/review-phase.sh"
_TIMEOUT_TREE = f"{_CHECKOUT}/scripts/timeout-tree.sh"


def RunsInOrder(check: Checker, step_odict: dict, *names: str) -> None:
    """Asserts that the named steps ran, in that order."""
    check([name for name in step_odict if name in names] == list(names))


def NeverRunsPhase(check: Checker, step_odict: dict, phase: str) -> None:
    """Asserts that no step ran a phase of review-phase.sh."""
    for name, recorded in step_odict.items():
        check(
            f"{name} does not run {phase}",
            phase not in recorded.get("cmd", []),
        )


def EnvIs(
    check: Checker, step_odict: dict, name: str, key: str, value: str | None
) -> None:
    """Asserts the environment variable a step was given."""
    check((step_odict[name].get("env") or {}).get(key) == value)


def _manifest(needs_model: bool = True, numbers: tuple[int, ...] = (_PR,)):
    return {
        "needs_model": needs_model,
        "auto_mode": True,
        "target_repo_path": "/home/reviewer/brave-core",
        "prs": [
            {
                "number": number,
                "worktree_path": f"{_WORK_DIR}/pr_{number}/source",
            }
            for number in numbers
        ],
        "cached_prs": [],
        "errors": [],
    }


def GenTests(api: TEST_DEPS):
    configured = api.env.set("REVIEWER_CHECKOUT", _CHECKOUT) + api.env.on_path(
        "gclient", "/agent/depot_tools/gclient"
    )
    pointer = json.dumps(
        {"work_dir": _WORK_DIR, "manifest": f"{_WORK_DIR}/manifest.json"}
    )

    def prepared(manifest=None, findings: dict[int, int] | None = None):
        manifest = _manifest() if manifest is None else manifest
        findings = {_PR: 2} if findings is None else findings
        steps = (
            api.step_data("prepare", stdout=api.raw_io.output_text(pointer))
            + api.step_data("read manifest", api.file.read_json(manifest))
            + api.step_data("read reviewed manifest", api.file.read_json(manifest))
        )
        for number, count in findings.items():
            steps += api.step_data(
                f"read findings of PR {number}",
                api.file.read_json({"violations": [{"line": n} for n in range(count)]}),
            )
        return steps

    dry = api.properties(selector=f"#{_PR}")
    posting = api.properties(selector=f"#{_PR}", post=True)

    yield api.test(
        "dry run",
        dry,
        configured,
        prepared(),
        api.post_process(
            RunsInOrder,
            "sync target repo",
            "prepare",
            "read manifest",
            "review session",
            "clean up worktrees",
            "read reviewed manifest",
            "read findings of PR 1668",
            "keep findings of PR 1668",
        ),
        api.post_process(post_process.DoesNotRun, "collect and post"),
        api.post_process(NeverRunsPhase, "collect"),
        api.post_process(post_process.DoesNotRun, "clone depot_tools"),
        api.post_process(
            post_process.StepCommandContains,
            "prepare",
            [_AS_REVIEWER, "--", _PHASE, "prepare", "--", "#1668", "open", "--auto"],
        ),
        api.post_process(
            post_process.StepCommandContains,
            "review session",
            [_AS_REVIEWER, "--", _TIMEOUT_TREE, "7200", _PHASE, "session"],
        ),
        api.post_process(EnvIs, "prepare", "BOT_INSTANCE", None),
        api.post_process(
            post_process.SummaryMarkdown,
            "Would have posted the review of 1 PR(s):\n"
            "- #1668: 2 finding(s)\n\n"
            "Dry run: nothing was posted and the reviewed state was not "
            f"advanced.\n\nWork directory: {_WORK_DIR}; kept in "
            "review-results/.",
        ),
        api.post_process(post_process.StatusSuccess),
    )
    yield api.test(
        "with every option",
        api.properties(
            selector="1d",
            state="closed",
            full=True,
            reviewer_priority=True,
            max_prs=3,
            model="opus",
            instance="staging",
            session_timeout_seconds=600,
        ),
        configured,
        prepared(),
        api.post_process(
            post_process.StepCommandContains,
            "prepare",
            [
                "1d",
                "closed",
                "--auto",
                "--reviewer-priority",
                "--full",
                "--max-prs",
                "3",
            ],
        ),
        api.post_process(
            post_process.StepCommandContains,
            "review session",
            [
                _AS_REVIEWER,
                "--",
                _TIMEOUT_TREE,
                "600",
                _PHASE,
                "session",
                "--work-dir",
                _WORK_DIR,
                "--model",
                "opus",
            ],
        ),
        api.post_process(EnvIs, "prepare", "BOT_INSTANCE", "staging"),
        api.post_process(EnvIs, "review session", "BOT_INSTANCE", "staging"),
        api.post_process(post_process.StatusSuccess),
    )
    yield api.test(
        "no PR needs a model",
        dry,
        configured,
        prepared(_manifest(needs_model=False, numbers=()), {}),
        api.post_process(post_process.MustRun, "select candidates"),
        api.post_process(post_process.DoesNotRun, "review session"),
        api.post_process(
            post_process.StepCommandContains,
            "select candidates",
            [_PHASE, "select", "--work-dir", _WORK_DIR],
        ),
        api.post_process(
            post_process.SummaryMarkdown,
            "No PR needed a review.\n\nDry run: nothing was posted and the "
            f"reviewed state was not advanced.\n\nWork directory: {_WORK_DIR}; "
            "kept in review-results/.",
        ),
        api.post_process(post_process.StatusSuccess),
    )
    yield api.test(
        "selecting fails",
        dry,
        configured,
        prepared(_manifest(needs_model=False)),
        api.step_data("select candidates", retcode=1),
        api.post_process(post_process.StatusFailure),
    )
    yield api.test(
        "posting",
        posting,
        configured,
        prepared(),
        api.post_process(RunsInOrder, "review session", "collect and post"),
        api.post_process(
            post_process.StepCommandContains,
            "collect and post",
            [_PHASE, "collect", "--work-dir", _WORK_DIR],
        ),
        api.post_process(post_process.DoesNotRun, "clean up worktrees"),
        api.post_process(
            post_process.SummaryMarkdown,
            "Posted the review of 1 PR(s):\n- #1668: 2 finding(s)\n\n"
            f"Work directory: {_WORK_DIR}; kept in review-results/.",
        ),
        api.post_process(post_process.StatusSuccess),
    )
    yield api.test(
        "posting after a failed session",
        posting,
        configured,
        prepared(),
        api.step_data("review session", retcode=1),
        api.post_process(RunsInOrder, "review session", "collect and post"),
        api.post_process(
            post_process.SummaryMarkdownRE,
            "(?s)The review session failed with exit code 1.*Reviewed 1 PR",
        ),
        api.post_process(post_process.StatusFailure),
    )
    yield api.test(
        "collecting fails",
        posting,
        configured,
        prepared(),
        api.step_data("collect and post", retcode=1),
        api.post_process(post_process.StatusFailure),
    )
    yield api.test(
        "the session runs over",
        dry,
        configured,
        prepared(),
        api.step_data("review session", retcode=124),
        api.post_process(post_process.MustRun, "clean up worktrees"),
        api.post_process(
            post_process.SummaryMarkdownRE,
            "The review session ran over 7200 seconds.",
        ),
        api.post_process(post_process.StatusFailure),
    )
    yield api.test(
        "a validator wrote nothing",
        dry,
        configured,
        prepared(findings={}),
        api.step_data(
            "read findings of PR 1668",
            api.file.read_json(None, errno_name="ENOENT"),
        ),
        api.post_process(post_process.DoesNotRun, "keep findings of PR 1668"),
        api.post_process(post_process.SummaryMarkdownRE, "- #1668: no usable results"),
        api.post_process(post_process.StatusSuccess),
    )
    yield api.test(
        "the reviewed manifest is unreadable",
        dry,
        configured,
        prepared(),
        api.step_data(
            "read reviewed manifest",
            api.file.read_json(None, errno_name="ENOENT"),
        ),
        api.post_process(post_process.MustRun, "keep manifest"),
        api.post_process(post_process.StatusSuccess),
    )
    yield api.test(
        "the target repo does not sync",
        dry,
        configured,
        api.step_data("sync target repo", retcode=1),
        api.post_process(post_process.DoesNotRun, "prepare"),
        api.post_process(post_process.StatusException),
        status="EXCEPTION",
    )
    yield api.test(
        "prepare fails",
        dry,
        configured,
        api.step_data("prepare", retcode=1),
        api.post_process(post_process.DoesNotRun, "read manifest"),
        api.post_process(post_process.StatusException),
        status="EXCEPTION",
    )
    yield api.test(
        "prepare names no work directory",
        dry,
        configured,
        api.step_data("prepare", stdout=api.raw_io.output_text("not json")),
        api.post_process(post_process.DoesNotRun, "read manifest"),
        api.post_process(post_process.StatusException),
        status="EXCEPTION",
    )
    yield api.test(
        "the manifest is unreadable",
        dry,
        configured,
        api.step_data("prepare", stdout=api.raw_io.output_text(pointer)),
        api.step_data("read manifest", api.file.read_json(None, errno_name="ENOENT")),
        api.post_process(post_process.DoesNotRun, "review session"),
        api.post_process(post_process.StatusException),
        status="EXCEPTION",
    )
    yield api.test(
        "no reviewer checkout",
        dry,
        api.post_process(post_process.DoesNotRun, "sync target repo"),
        api.post_process(post_process.StatusException),
        status="EXCEPTION",
    )
    yield api.test(
        "no selector",
        configured,
        api.post_process(post_process.DoesNotRun, "sync target repo"),
        api.post_process(post_process.StatusFailure),
    )
    yield api.test(
        "a selector that is an option",
        api.properties(selector="--post"),
        configured,
        api.post_process(post_process.DoesNotRun, "sync target repo"),
        api.post_process(post_process.StatusFailure),
    )
    yield api.test(
        "an unknown state",
        api.properties(selector="1d", state="merged"),
        configured,
        api.post_process(post_process.DoesNotRun, "sync target repo"),
        api.post_process(post_process.StatusFailure),
    )
