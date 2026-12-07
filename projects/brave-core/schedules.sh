#!/bin/bash
# brave-core's cron jobs. Sourced by scripts/sync-schedules.sh, which supplies
# the variables and the bot_cron_* helpers (scripts/lib/cron-jobs.sh) and wraps
# what the group prints in a crontab block for this project alone.
#
# Every job is gated: the gate script exits non-zero when there is nothing to
# do, before any fetch, so an idle day costs nothing. Weekday schedules (1-5 =
# Mon-Fri) run more often than weekend ones (0,6 = Sat-Sun).
#
# This repo only reviews, so there is one group, and it is a function that
# prints its lines: `make schedules` (or `make schedules-review`) installs it.

schedule_review() {
  echo ""
  echo "# Review PRs — skip if no recent open PRs"
  echo "# Gate check runs before git sync to avoid wasted fetches"
  local slots_label="${BOT_REVIEW_SLOTS:-Three}"
  echo "# $slots_label slots, the same count the review-request poll below asks for: a"
  echo "# sweep asking for one would take slot 1 only, and exit doing nothing"
  echo "# every time a poll happened to be holding it."
  echo "# Weekdays: 2x/day"
  bot_cron_job "0 13,20 * * 1-5" "./scripts/check-new-prs.sh" \
    "./scripts/sync-target-repo.sh && $(bot_cron_as_reviewer "$(bot_cron_review review-prs '1d open --auto --reviewer-priority' 3 "$BOT_REVIEW_MODEL")")" \
    "review-prs-cron.log"
  echo "# Weekends: once/day at noon"
  bot_cron_job "0 12 * * 0,6" "./scripts/check-new-prs.sh" \
    "./scripts/sync-target-repo.sh && $(bot_cron_as_reviewer "$(bot_cron_review review-prs '1d open --auto --reviewer-priority' 3 "$BOT_REVIEW_MODEL")")" \
    "review-prs-cron.log"

  # On: projects/brave-core/profile.json sets "requestReviews": true, and so does
  # having more than one config (see bot_cron_request_reviews_enabled). Set it
  # false (in the profile, or schedules.requestReviews in one config) and run
  # `make schedules` to stop that one requesting the reviews.
  if bot_cron_request_reviews_enabled; then
    echo ""
    echo "# Request a review from the bot on new PRs, new commits and drafts marked ready"
    echo "# No model and no gate: one GraphQL query, and a request only for a member's PR."
    echo "# Every 5 min, two minutes before the poll below so a request is answered on its"
    echo "# next run. Minutes are offset from bravebot's copy of this job."
    echo "# On because projects/brave-core/profile.json sets \"requestReviews\": true."
    bot_cron_request_reviews "2,7,12,17,22,27,32,37,42,47,52,57 * * * *"
  fi

  echo ""
  echo "# Review requested from the bot, or an org member pinging it — skip unless someone asked"
  echo "# Gate check runs before git sync to avoid wasted fetches (288 runs/day, most exit early)"
  echo "# Every 5 min, on minutes no other job here uses. A review runs for far"
  echo "# longer than the gap between polls, so runs overlap rather than waiting:"
  echo "# ${BOT_REVIEW_SLOTS:-three} review-prs slots, shared with the sweep above, and a lock per PR"
  echo "# inside the job so two runs never review the same one."
  bot_cron_job "4,9,14,19,24,29,34,39,44,49,54,59 * * * *" "./scripts/check-review-requests.sh" \
    "./scripts/sync-target-repo.sh && $(bot_cron_as_reviewer "$(bot_cron_review_requested)")" \
    "review-requested-cron.log"
}
