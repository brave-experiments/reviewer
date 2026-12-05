# Queueing a merge after approval

When every reviewer account of a project has approved a pull request, the reviewer asks GitHub
to merge it. The decision is `scripts/enqueue-approved.py`, a script that reads GitHub and
applies fixed rules. No model reads the PR for this and none runs, so it costs no tokens and the
same PR always gets the same answer.

## Which projects

Only a project whose profile sets `review.enqueueWhenApproved` to `true`. Only a JSON `true`
counts. `projects/bravebot/profile.json` sets it; `brave-core` and `default` do not, and a project
without the key never has a merge requested by the bot.

## When it runs

Right after a review run approves a PR (`post-review.py`, and `prepare-review.py` for a PR whose
review was cached), and after a clean review that found this account had already approved. The
script is run outside the agent session, as the reviewer account, like the other scripts that talk
to GitHub. The session never holds the token and never runs it.

With two reviewer accounts, the one that approves second is the one that queues the merge: when
the first account approves, the second has not, so the script leaves the PR alone.

## What it checks

The PR is queued only when all of these hold:

- it is open, not a draft, and not already queued or set to auto-merge
- it does not carry the `human-review-required` label
- GitHub reports it `MERGEABLE`, and no check has failed. A check still running is left to GitHub:
  `gh pr merge` with no strategy turns on auto-merge, which waits for the required checks
- every reviewer account configured for the repository, from `config.json` and each
  `config.<name>.json` whose `project.prRepository` matches, has an approval as its latest review,
  on the PR's current head commit
- nobody's latest review requests changes
- no review thread is unresolved

Labels and review threads that were not all read (more than 100) count as a refusal, since the one
unread could be the one that stops the merge.

## What it runs

```sh
gh pr merge <number> --repo <owner>/<name> --match-head-commit <head>
```

No merge strategy is passed, so the repository's merge queue and its required checks decide the
merge, and `--match-head-commit` pins it to the head commit that was read, so a push after the read
is not merged unreviewed.

By hand:

```sh
./scripts/as-reviewer.sh -- python3 scripts/enqueue-approved.py 4952 --dry-run
```

It prints `{"queued": true|false, "reason": "..."}` and exits 0 only when the PR was queued (or
would be, with `--dry-run`). The review logs one `ENQUEUE:` line per attempt with the same reason.
A refusal or a failure is only logged: it never undoes the approval.

## Account permission

The reviewer account needs permission to merge into the base branch for `gh pr merge` to be
accepted. When GitHub refuses, the reason in the `ENQUEUE:` line says so.
