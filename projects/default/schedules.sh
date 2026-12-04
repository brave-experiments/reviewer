#!/bin/bash
# The cron jobs a project gets when its profile defines none of its own.
# Sourced by scripts/sync-schedules.sh, which supplies the variables and the
# bot_cron_* helpers (scripts/lib/cron-jobs.sh) and wraps what the group
# prints in a crontab block for this project alone.
#
# A project that wants different jobs, or the same jobs at different hours,
# copies this file to projects/<name>/schedules.sh.

schedule_review() {
  echo ""
  echo "# Review PRs — skip if no recent open PRs"
  echo "# Gate check runs before git sync to avoid wasted fetches"
  echo "# Weekdays: 2x/day"
  bot_cron_job "0 13,20 * * 1-5" "./scripts/check-new-prs.sh" \
    "./scripts/sync-target-repo.sh && $(bot_cron_as_reviewer "$(bot_cron_review review-prs '1d open --auto --reviewer-priority' '' "$BOT_REVIEW_MODEL")")" \
    "review-prs-cron.log"
  echo "# Weekends: once/day at noon"
  bot_cron_job "0 12 * * 0,6" "./scripts/check-new-prs.sh" \
    "./scripts/sync-target-repo.sh && $(bot_cron_as_reviewer "$(bot_cron_review review-prs '1d open --auto --reviewer-priority' '' "$BOT_REVIEW_MODEL")")" \
    "review-prs-cron.log"

  # Off unless schedules.requestReviews is true in the config, the profile says so,
  # or the checkout has more than one config (then every one requests for its own
  # reviewer account). See bot_cron_request_reviews_enabled.
  if bot_cron_request_reviews_enabled; then
    echo ""
    echo "# Request a review from the bot on new PRs, new commits and drafts marked ready"
    echo "# No model and no gate: one GraphQL query, and a request only for a member's PR."
    echo "# Every 5 min; a named instance's minutes move by its schedules.minuteOffset."
    bot_cron_request_reviews "2,7,12,17,22,27,32,37,42,47,52,57 * * * *"
  fi
}
