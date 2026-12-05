# Working in this repository

## Always use a git worktree

Do not edit, commit or branch in the main checkout of this repository. Every change,
however small, is made in its own git worktree on its own branch.

The main checkout is what the cron jobs run from. They start with
`git fetch origin && git reset --hard origin/main` there, so an uncommitted edit made in
it is thrown away the next time a job fires, and a branch checked out in it changes the
code the reviewers run.

```sh
git fetch origin
git worktree add -b <branch> ../reviewer-wt-<name> origin/main
cd ../reviewer-wt-<name>
# edit, test (make lint test), commit, push, open the PR from here
```

- Put the worktree beside the main checkout as `../reviewer-wt-<name>`.
- Base it on `origin/main`, not on whatever the main checkout has.
- Leave the main checkout on `main` with no local changes.
- When the PR is merged, remove the worktree: `git worktree remove ../reviewer-wt-<name>`.

## Before a PR

Run `make lint test` in the worktree. `make format` fixes the formatting `make lint` reports.
