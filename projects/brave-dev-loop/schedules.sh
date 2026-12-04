#!/bin/bash
# The cron jobs for reviewing brave-dev-loop's own pull requests. Sourced by
# scripts/sync-schedules.sh, which supplies the variables and the bot_cron_*
# helpers (scripts/lib/cron-jobs.sh).
#
# No sync-target-repo.sh in front of the command, unlike every other
# project's. That script moves a fork's default branch onto upstream's, and
# brave-dev-loop has no fork and no upstream remote, so it would exit having
# done nothing.
#
# The hour dodges the other two deployments a machine can be running:
# bravebot's reviews start at :30 and brave-core's on the hour.

schedule_review() {
  echo ""
  echo "# Review PRs — skip if no recent open PRs"
  echo "# Daily: once, late, after the day's human pull requests have landed"
  bot_cron_job "30 21 * * *" "./scripts/check-new-prs.sh" \
    "$(bot_cron_as_reviewer "$(bot_cron_review review-prs '1d open --auto --reviewer-priority' '' "$BOT_REVIEW_MODEL")")" \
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
