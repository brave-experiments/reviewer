# Review recipes

`recipes.cfg` declares the reviewer's recipes for brave-core's recipes engine:
the repository is named `reviewer`, its recipes are here, and it uses the
modules of brave-core's `base` repository.

`recipes/review.py` runs the phases of a `/review-prs` run as separate steps,
in place of `scripts/review-session.sh`. Each phase runs as the reviewer, through
`scripts/as-reviewer.sh` and `scripts/review-phase.sh`, in the checkout that
`REVIEWER_CHECKOUT` names:

1. `sync target repo` runs `scripts/sync-target-repo.sh`, as the cron jobs do.
2. `prepare` runs `prepare-review.py`, which fetches the PRs and writes the
   prompts into a work directory.
3. `review session` runs the confined agent session, under
   `scripts/timeout-tree.sh`, with no GitHub token. When no PR needs a model,
   `select candidates` runs in its place, as `review-session.sh` does.
4. `collect and post` runs `collect-results.py`, the only phase that writes to
   GitHub, files proposals and labels, and advances the reviewed state. It
   runs only when the `post` property is set.

Without `post` the run is a dry run. `clean up worktrees` removes the run's
worktrees, which `collect-results.py` removes otherwise, and the build's
summary says which PRs would have been posted and how many findings the
validators kept for each. The manifest and each PR's `validated.json` are kept
in `review-results/` in the workspace, for the job to archive; the work
directory itself stays where `prepare-review.py` made it. Nothing is written to
GitHub, and the reviewed state is as the run found it, so a later run with
`post` reviews the same PRs.

A prepare failure is an infrastructure failure. A failed or overrunning session
fails the build, and so does a failed collection when posting.

## Properties

| Property | Meaning |
| --- | --- |
| `selector` | What `prepare-review.py` selects: `#1668`, `1d` or `page2`. |
| `state` | `open` (the default), `closed` or `all`. |
| `full`, `reviewer_priority`, `max_prs` | The options of `prepare-review.py` of those names. |
| `model` | The model of the agent session; the config's if empty. |
| `instance` | The named config, `config.<instance>.json`; the environment's `BOT_INSTANCE` if empty. |
| `session_timeout_seconds` | How long the session may run; 7200 if 0. |
| `post` | Posts what the validators kept. Off by default. |

The environment's `REVIEWER_CHECKOUT` names the reviewer's checkout, with its
`config*.json`, its agent links (`make link-agents`) and `.envrc`'s settings.
Everything else the agent session needs comes from the environment of the
build, which `scripts/review-phase.sh session` leaves as it is but for the
GitHub tokens: for Bedrock, `CLAUDE_CODE_USE_BEDROCK`, `AWS_REGION`,
`AWS_PROFILE` and the models the `sonnet` and `opus` aliases name
(`ANTHROPIC_DEFAULT_SONNET_MODEL` and `ANTHROPIC_DEFAULT_OPUS_MODEL`).

`recipe_modules/reviewer_session/` runs the phases and keeps the results.

## Tests

The recipes' tests run on the engine of a brave-core checkout, at a commit with
support for other repositories:

```sh
BRAVE_CORE_RECIPES_ENGINE=<checkout>/tools/recipes/engine.py make test-recipes
```

`vpython3 "$BRAVE_CORE_RECIPES_ENGINE" test train --recipes-repo . --repo reviewer`
writes the expectations in `*.expected/`. `tests/test_review_phase.py` tests
`scripts/review-phase.sh`, with stubs for the skill's scripts and the agent.
