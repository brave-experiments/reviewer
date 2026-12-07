# Several configs in one checkout (instances)

One checkout can run more than one reviewer: different accounts, projects or repositories,
each with its own config, its own cache and its own cron schedule. The config you already
have is the default instance and nothing about it changes.

| | Default instance | Named instance `foo` |
| --- | --- | --- |
| Config | `config.json` | `config.foo.json` |
| State (cache, `_last_run`, locks, attempt counts, org members, PR images) | `.ignore/` | `.ignore/instances/foo/` |
| Worktrees | `/var/tmp/review-prs/` | `/var/tmp/review-prs/instances/foo/` |
| Cron block marker | `reviewer (<project>:review)` | `reviewer (<project>@foo:review)` |
| Cron lines | as before | `export BOT_INSTANCE=foo` before `source .envrc` |
| Syncs and resets the shared target checkout | yes | no |
| Reads the target checkout when a worktree fails | only outside auto mode, as before | never |

`BOT_INSTANCE=foo` selects the instance for every script. A name that has no
`config.foo.json` stops the job with an error: it never falls back to `config.json`, since
that would run the job as the wrong account. Names are lowercase letters, digits, `-` and
`_`; `default`, `example` and `test` are reserved.

## Adding or changing a config

```sh
make setup                     # asks which config to change, or to add a new one
make init                      # the same
make setup INSTANCE=foo        # straight to config.foo.json (creates it when missing)
make setup INSTANCE=default    # straight to config.json
```

With more than one config, `make setup` lists them with their repository and reviewer and
asks which to reconfigure, or to add a new one. A new config takes its repository answers
from the first existing config. It never takes that config's reviewer account: you give the
second bot's own username and log in to it, as you did for the first. The reviewer's `gh`
login already lives in a directory per account (`~/.config/gh-<username>`), so two accounts
do not touch each other, provided each is logged in with `--insecure-storage` (`make setup`
does this). Logins kept in the system keyring are shared by every directory, and the
last one in replaces the others' tokens; see [reviewer account](reviewer-account.md).

A new named config of the same org starts from the default config's `org-members.txt`.
Listing the org's members with an account that does not belong to it returns only the
public ones, and a PR whose author is missing from the list gets no review request.

A named config also asks for a **minute offset** (`schedules.minuteOffset`). It is added to
each minute of every job so the two bots do not poll GitHub at the same moments.

Every config also asks which **model** its agent uses (`reviewer.claudeModel` or
`reviewer.bravebotModel`; see [review agents](review-agents.md#models)), and which model each
review pass (detect and validate) runs on. They are separate, so
one checkout can run a Claude reviewer and a second reviewer account on an OpenAI model.

## Schedules

```sh
make schedules                    # a block for every config: config.json and each config.<name>.json
make schedules INSTANCE=foo       # only foo's (INSTANCE=default is config.json)
make view-schedules               # every config in turn; INSTANCE=foo for one
make remove-schedules             # every block; INSTANCE=foo for one
```

With one config these behave exactly as they did. Installing, viewing or removing one
instance's block never touches another's, even when they share a project name, because the
marker carries the instance.

Because GitHub asks for a review from a named account, two reviewers on one repository
each need their own request. With more than one config, every instance therefore gets the
five-minute `request-reviews.sh` job in its own block, run as its own account, with its
minutes moved by its `schedules.minuteOffset`. This applies to every profile. A config can
override it with `"schedules": {"requestReviews": true | false}`, which outranks both the
profile's `requestReviews` and the several-config default; only a JSON boolean counts.

The request job asks for a review as soon as a PR is new or has commits since the last
review. It can be told to wait for a PR to go quiet: set `REQUEST_REVIEWS_COOLDOWN_HOURS`
before `source .envrc` in the cron line, or pass `--cooldown-hours N`, and it only asks once
the PR's last update (a push, a comment, a label) is at least N hours old. The default is `0`,
off: any comment or label restarts that wait, so a default of several hours left new PRs
without a request and kept review-fix pushes from being picked up. The setting is shared by
every config. A person clicking "Request review" is never held back.

## One shared checkout, worktrees only

Instances may share `project.targetRepoPath`. That is safe because a named instance only
ever reads the checkout through per-PR worktrees:

- Its schedule never runs `sync-target-repo.sh` (it exits 0 saying so), so nothing resets
  the working tree under the other config. The default instance does the syncing.
- If a worktree cannot be made for a PR, that PR is dropped with an error, in every mode.
  Falling back to reading the checkout would read the default branch while the other
  config may be resetting it.
- Its worktrees live under their own directory, so the 24-hour stale-worktree prune of one
  config cannot reach another's.

The **git lock** (`.ignore/.git-<repo>.lock`) is not per instance. Worktrees share one `.git`,
and two `git fetch` or `git worktree add` calls at once fail with "cannot lock ref", so every
instance takes the same lock for the same repository. The review and ping locks, the attempt
counters and the cache are per instance, so one config never blocks another's sessions or
overwrites its record of what it last reviewed.

The cron jobs still start with `git fetch origin && git reset --hard origin/<branch>` in
this bot checkout, as they do for one config. Two instances running that at the same moment
is a no-op unless a commit just landed; the minute offset keeps them apart.
