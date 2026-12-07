#!/bin/bash
# Helpers for writing a project's cron jobs.
#
# The jobs themselves live in projects/<profile>/schedules.sh, one file per
# project, and every line in them is built from these functions so that every
# job gets the same prologue: the repo directory, the loaded config, its gate, and
# a hard reset of this repo to the branch the jobs run from.
#
# sync-schedules.sh sources this file and sets the variables the functions
# read before it sources the profile's schedules.sh:
#
#   PROJECT_ROOT      absolute path of this directory
#   BOT_REPO_BRANCH   branch the jobs check out and reset to
#   LOG_DIR           where job output is appended

# Shift the minute field of a schedule by BOT_MINUTE_OFFSET (0 when unset), so
# two instances installed on one machine do not fire on the same minutes. Only
# the minutes move, modulo 60; the hours stay, which is fine for an offset that
# only needs to tell two instances apart. The other four fields pass through.
bot_cron_offset_minutes() {
  local schedule="$1" offset="${BOT_MINUTE_OFFSET:-0}"
  local minutes rest m out=""
  # No offset, or one that is not a number: the schedule is written as given.
  if [[ ! "$offset" =~ ^[0-9]+$ ]] || [ "$offset" -eq 0 ]; then
    printf '%s\n' "$schedule"
    return
  fi
  minutes="${schedule%% *}"
  rest="${schedule#* }"
  for m in ${minutes//,/ }; do
    # `*`, `*/5` and ranges are left alone: only plain minutes can be shifted.
    [[ "$m" =~ ^[0-9]+$ ]] && m=$(( (m + offset) % 60 ))
    out="${out:+$out,}$m"
  done
  printf '%s %s\n' "$out" "$rest"
}

# One crontab line.
#
#   bot_cron_job "<schedule>" "<gate>" "<command>" "<log file name>"
#
# The gate is a script that exits non-zero when there is nothing to do; it runs
# before the git sync so a job with no work costs no fetches. Pass "" for a job
# that always runs.
#
# The gate stays outside the `{ ...; }` group so a routine "nothing to do" skip
# stays quiet: its stdout goes nowhere. Its stderr goes to the job's log, so a
# gate that skipped because it could not get an answer -- gh down, rate limited,
# signed out -- says so there. Everything after it -- the git sync and the
# command itself -- goes inside, so the redirect captures the WHOLE chain rather
# than only its last command. Without the group, a failure in `git fetch` or
# `git checkout` breaks the `&&` chain before reaching the redirected command,
# and the job dies with nothing in its log at all: cron mails the output into
# the void and the operator sees a job that simply stopped running.
bot_cron_job() {
  local schedule="$1" gate="$2" command="$3" log="$4"
  local line="$(bot_cron_offset_minutes "$schedule") cd $PROJECT_ROOT"
  # A named instance is exported before .envrc is sourced, so the config and
  # state it loads (and everything the job starts) are that instance's. The
  # default instance writes the line it always did.
  [ -n "${BOT_INSTANCE:-}" ] && line="$line && export BOT_INSTANCE=$BOT_INSTANCE"
  line="$line && source .envrc"
  [ -n "$gate" ] && line="$line && $gate 2>> $LOG_DIR/$log"
  line="$line && { git fetch origin && git checkout $BOT_REPO_BRANCH && git reset --hard origin/$BOT_REPO_BRANCH"
  printf '%s && %s ; } >> %s/%s 2>&1\n' "$line" "$command" "$LOG_DIR" "$log"
}

# The command for a scheduled /review-prs sweep: scripts/review-session.sh,
# which runs prepare-review.py and collect-results.py itself and starts the
# agent session between them with no GitHub token and narrow permissions.
# Held under a named lock so two schedules never run the same job twice over
# one directory.
#
#   bot_cron_review <lock name> '<prepare-review.py args>' [slots] [model]
#
# `slots` makes the lock a counting semaphore instead of a single instance.
# Every job sharing a lock name has to ask for the same count: a job that asks
# for one takes slot 1 only, so it exits doing nothing whenever a job asking
# for three happens to hold that slot. Pass '' for one instance when a model
# follows. `model` is passed as `--model`.
bot_cron_review() {
  local slots="${BOT_REVIEW_SLOTS:-${3:-}}" model="${4:-}"
  printf "./scripts/with-lock.sh %s%s -- ./scripts/review-session.sh%s -- %s" \
    "$1" "${slots:+ --slots $slots}" "${model:+ --model $model}" "$2"
}

# Polls share the sweep's review-prs lock pool.
bot_cron_review_requested() {
  printf './scripts/with-lock.sh review-prs --slots %s --timeout 14400 -- ./scripts/review-requested.sh' \
    "${BOT_REVIEW_SLOTS:-3}"
}

# Does this project's profile turn on a flag? Reads a top-level boolean from
# projects/<profile>/profile.json when the schedules are installed, so a tracked
# file decides it, the same on every machine. Absent, false or unreadable is off.
#
#   bot_cron_profile_flag requestReviews && bot_cron_request_reviews "<schedule>"
bot_cron_profile_flag() {
  local file="$BOT_PROFILE_DIR/profile.json"
  [ -f "$file" ] || return 1
  [ "$(jq -r --arg k "$1" '.[$k] == true' "$file" 2>/dev/null)" = "true" ]
}

# Should this config's schedule request reviews from its reviewer account?
# The first of these that has an answer decides:
#
#   1. schedules.requestReviews in this config (true or false), so one instance
#      can be turned on or off whatever the profile says;
#   2. requestReviews in the profile's profile.json (true or false);
#   3. whether the checkout has more than one config. Two reviewer accounts on one
#      repository each need their own request, since GitHub asks for a review from
#      a named account, so every instance requests for itself.
#
# Only a JSON true or false counts at 1 and 2; anything else is no answer.
#
#   bot_cron_request_reviews_enabled && bot_cron_request_reviews "<schedule>"
bot_cron_request_reviews_enabled() {
  local answer file="$BOT_PROFILE_DIR/profile.json"
  answer=$(jq -r '.schedules.requestReviews | if . == true or . == false then tostring else empty end' \
    "$BOT_CONFIG_FILE" 2>/dev/null || true)
  if [ -z "$answer" ] && [ -f "$file" ]; then
    answer=$(jq -r '.requestReviews | if . == true or . == false then tostring else empty end' \
      "$file" 2>/dev/null || true)
  fi
  case "$answer" in
    true) return 0 ;;
    false) return 1 ;;
  esac
  [ "$(bot_instances | wc -l)" -gt 1 ]
}

# The job that requests a review from the reviewer account on the PRs that need
# one (scripts/request-reviews.sh), in place of a pull_request_target workflow in
# the PR repository. It uses no model, so no gate stands in front of it: the
# script is itself the cheap question. It also skips the git sync the other jobs
# do, because it runs the checkout's scripts and fetches nothing from the repo
# under review. Its lock is its own, not a review-prs slot, so a day of long
# reviews cannot starve it, and a run that outlives the gap just makes the next
# one skip. Silent when there is nothing to request: only a request made, or a
# failure, reaches the log.
#
#   bot_cron_request_reviews "<schedule>"
bot_cron_request_reviews() {
  local log="request-reviews-cron.log"
  local line="$(bot_cron_offset_minutes "$1") cd $PROJECT_ROOT"
  [ -n "${BOT_INSTANCE:-}" ] && line="$line && export BOT_INSTANCE=$BOT_INSTANCE"
  line="$line && source .envrc"
  printf '%s && %s >> %s/%s 2>&1\n' "$line" \
    "$(bot_cron_as_reviewer "./scripts/with-lock.sh request-reviews --timeout 600 -- ./scripts/request-reviews.sh")" \
    "$LOG_DIR" "$log"
}

# Wrap a command so it runs as the reviewer account (scripts/as-reviewer.sh).
# Always wrapped: as-reviewer.sh reads config.json when the job fires and stops
# if reviewer.username is unset or not logged in.
#
#   bot_cron_as_reviewer '<command>'
bot_cron_as_reviewer() {
  printf './scripts/as-reviewer.sh -- %s' "$1"
}
