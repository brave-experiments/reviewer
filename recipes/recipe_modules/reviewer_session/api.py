"""The `reviewer_session` module API."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PB.recipe_engine import result as result_pb
from recipe_api import RecipeApi

if TYPE_CHECKING:
    import config_types
    from recipe_modules.reviewer import reviewer_session

# The directory of the workspace that holds what a run keeps.
RESULTS_DIRECTORY = "review-results"

# What timeout-tree.sh exits with when it killed the command for running over.
_EXIT_TIMEOUT = 124


@dataclasses.dataclass(frozen=True)
class Review:
    """What to review, and whether to post it."""

    # What prepare-review.py selects: `#1668`, `1d` or `page2`.
    selector: str
    # `open`, `closed` or `all`.
    state: str = "open"
    full: bool = False
    reviewer_priority: bool = False
    # At most this many PRs; 0 is no limit.
    max_prs: int = 0
    # The model of the agent session; empty is the config's.
    model: str = ""
    # The named config, `config.<instance>.json`; empty is the job's
    # environment's BOT_INSTANCE, or else config.json.
    instance: str = ""
    # How long the agent session may run, in seconds.
    session_timeout: int = 7200
    # Whether to post what the validators kept. Without it nothing is written
    # to GitHub and the reviewed state is left as it was.
    post: bool = False


@dataclasses.dataclass(frozen=True)
class PrFindings:
    """What the validators kept for one PR."""

    number: int
    # None when the validator wrote no usable results.
    findings: int | None


@dataclasses.dataclass(frozen=True)
class ReviewResult:
    """How a run went, as a build's result."""

    # A `result_pb` status.
    status: int
    # The build's summary, in Markdown.
    summary: str
    work_dir: str = ""
    prs: tuple[PrFindings, ...] = ()


class ReviewerSessionApi(RecipeApi):
    """Runs a /review-prs run as the steps review-session.sh runs together.

    `prepare-review.py` fetches the PRs and writes the prompts, the agent
    session reads untrusted text with no GitHub token, and `collect-results.py`
    is the one phase that writes to GitHub and advances the reviewed state.
    Each runs as the reviewer, through scripts/as-reviewer.sh and
    scripts/review-phase.sh, in a checkout of the reviewer that has its config
    and its agent links. A run that does not post never runs the last.
    """

    m: reviewer_session.DEPS

    def run(self, checkout: Path | config_types.Path, review: Review) -> ReviewResult:
        """Runs the phases on a checkout, and keeps what the validators kept.

        The validated findings of each PR, and the manifest, are written under
        `review-results/` in the workspace.

        Args:
            checkout: The reviewer's checkout.
            review: What to review.

        Returns:
            Success when the agent session and, when posting, the collection
            succeeded; failure when one did not; an infrastructure failure
            when the run could not be prepared.
        """
        env = {"BOT_INSTANCE": review.instance} if review.instance else {}
        with self.m.context(env=env):
            return self._run(checkout, review)

    def _run(self, checkout: Path | config_types.Path, review: Review) -> ReviewResult:
        scripts = checkout / "scripts"
        phase = [scripts / "as-reviewer.sh", "--", scripts / "review-phase.sh"]

        synced = self.m.step(
            "sync target repo",
            [scripts / "sync-target-repo.sh"],
            cwd=checkout,
            check=False,
        )
        if synced.retcode != 0:
            return ReviewResult(
                result_pb.INFRA_FAILURE,
                f"The target repository did not sync: exit code {synced.retcode}.",
            )

        arguments = [review.selector, review.state, "--auto"]
        if review.reviewer_priority:
            arguments.append("--reviewer-priority")
        if review.full:
            arguments.append("--full")
        if review.max_prs:
            arguments += ["--max-prs", str(review.max_prs)]
        prepared = self.m.step(
            "prepare",
            [*phase, "prepare", "--", *arguments],
            cwd=checkout,
            stdout=self.m.raw_io.output_text(),
            check=False,
        )
        work_dir = ""
        if prepared.retcode == 0:
            try:
                work_dir = self.m.json.loads(prepared.stdout)["work_dir"]
            except (ValueError, KeyError, TypeError):
                pass
        if not work_dir:
            return ReviewResult(
                result_pb.INFRA_FAILURE,
                "prepare-review.py did not prepare a run "
                f"(exit code {prepared.retcode}).",
            )
        manifest = self._read_json("read manifest", Path(work_dir) / "manifest.json")
        if not isinstance(manifest, dict):
            return ReviewResult(
                result_pb.INFRA_FAILURE,
                f"The manifest of {work_dir} could not be read.",
                work_dir,
            )

        failures: list[str] = []
        with_work_dir = ["--work-dir", work_dir]
        # A manifest that does not say gets a session, as review-session.sh has it.
        if manifest.get("needs_model") is False:
            selected = self.m.step(
                "select candidates",
                [*phase, "select", *with_work_dir],
                cwd=checkout,
                check=False,
            )
            if selected.retcode != 0:
                failures.append(
                    f"Selecting the candidates failed with exit code {selected.retcode}."
                )
        else:
            session = [
                scripts / "as-reviewer.sh",
                "--",
                scripts / "timeout-tree.sh",
                str(review.session_timeout),
                scripts / "review-phase.sh",
                "session",
                *with_work_dir,
            ]
            if review.model:
                session += ["--model", review.model]
            ran = self.m.step("review session", session, cwd=checkout, check=False)
            if ran.retcode == _EXIT_TIMEOUT:
                failures.append(
                    f"The review session ran over {review.session_timeout} seconds."
                )
            elif ran.retcode != 0:
                failures.append(
                    f"The review session failed with exit code {ran.retcode}."
                )

        if review.post:
            collected = self.m.step(
                "collect and post",
                [*phase, "collect", *with_work_dir],
                cwd=checkout,
                check=False,
            )
            if collected.retcode != 0:
                failures.append(
                    f"Collecting and posting failed with exit code {collected.retcode}."
                )
        else:
            self.m.step(
                "clean up worktrees",
                [*phase, "cleanup", *with_work_dir],
                cwd=checkout,
                check=False,
            )

        prs = self._keep_results(work_dir, manifest)
        return ReviewResult(
            result_pb.FAILURE if failures else result_pb.SUCCESS,
            self._summary(review, work_dir, prs, failures),
            work_dir,
            prs,
        )

    def _read_json(self, name: str, source: Path) -> Any:
        """Returns a file's JSON, or None when it is missing or not JSON."""
        try:
            return self.m.file.read_json(name, source, test_data={})
        except (self.m.file.Error, ValueError):
            return None

    def _keep_results(
        self, work_dir: str, manifest: dict[str, Any]
    ) -> tuple[PrFindings, ...]:
        """Writes the manifest and the validated findings under the results."""
        results = self.m.path.workspace / RESULTS_DIRECTORY
        self.m.file.ensure_directory("create results directory", results)
        # select-candidates.py recorded each PR's validation in it.
        reviewed = self._read_json(
            "read reviewed manifest", Path(work_dir) / "manifest.json"
        )
        self.m.file.write_json(
            "keep manifest",
            results / "manifest.json",
            reviewed if isinstance(reviewed, dict) else manifest,
            indent=2,
        )
        prs = []
        for pr in manifest.get("prs", []):
            number = int(pr["number"])
            data = self._read_json(
                f"read findings of PR {number}",
                Path(work_dir) / f"pr_{number}" / "validated.json",
            )
            if not isinstance(data, dict):
                prs.append(PrFindings(number, None))
                continue
            prs.append(PrFindings(number, len(data.get("violations", []))))
            self.m.file.ensure_directory(
                f"create results directory of PR {number}",
                results / f"pr_{number}",
            )
            self.m.file.write_json(
                f"keep findings of PR {number}",
                results / f"pr_{number}" / "validated.json",
                data,
                indent=2,
            )
        return tuple(prs)

    @staticmethod
    def _summary(
        review: Review,
        work_dir: str,
        prs: tuple[PrFindings, ...],
        failures: list[str],
    ) -> str:
        paragraphs = list(failures)
        if prs:
            if not review.post:
                verb = "Would have posted the review of"
            else:
                verb = "Reviewed" if failures else "Posted the review of"
            found = [
                f"- #{pr.number}: "
                + (
                    "no usable results"
                    if pr.findings is None
                    else f"{pr.findings} finding(s)"
                )
                for pr in prs
            ]
            paragraphs.append("\n".join([f"{verb} {len(prs)} PR(s):", *found]))
        else:
            paragraphs.append("No PR needed a review.")
        if not review.post:
            paragraphs.append(
                "Dry run: nothing was posted and the reviewed state was not advanced."
            )
        paragraphs.append(f"Work directory: {work_dir}; kept in {RESULTS_DIRECTORY}/.")
        return "\n\n".join(paragraphs)
