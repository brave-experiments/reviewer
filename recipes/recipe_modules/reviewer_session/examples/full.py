"""Example recipe exercising the `reviewer_session` module."""

from __future__ import annotations

from dataclasses import dataclass

import post_process
from PB.recipe_engine import result as result_pb
from recipe_api import RecipeScriptApi
from recipe_modules.base import depot_tools, env, path
from recipe_modules.reviewer import reviewer_session
from recipe_test_api import RecipeTestApi


@dataclass
class DEPS(RecipeScriptApi):
    depot_tools: depot_tools.API
    path: path.API
    reviewer_session: reviewer_session.API


@dataclass
class TEST_DEPS(RecipeTestApi):
    env: env.TEST_API


def RunSteps(api: DEPS) -> result_pb.RawResult:
    api.depot_tools.ensure_on_path()
    outcome = api.reviewer_session.run(
        api.path.workspace / "reviewer", reviewer_session.Review("#1")
    )
    return result_pb.RawResult(status=outcome.status, summary_markdown=outcome.summary)


def GenTests(api: TEST_DEPS):
    yield api.test(
        "no prepared run",
        api.env.on_path("gclient", "/agent/depot_tools/gclient"),
        api.step_data("prepare", retcode=1),
        api.post_process(post_process.DoesNotRun, "read manifest"),
        api.post_process(post_process.StatusException),
        status="EXCEPTION",
    )
