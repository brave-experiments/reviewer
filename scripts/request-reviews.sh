#!/bin/bash
# Request a review from the reviewer account on every open PR that needs one: a
# new PR, new commits since its last review, or a draft marked ready for review.
# Drafts and PRs from non-members are left alone. Uses no model, so a run costs
# no tokens whether it finds something or not. See lib/request_reviews.py for
# the rules.
#
# Replaces a `pull_request_target` workflow in the PR repository. Scheduled by
# projects/<profile>/schedules.sh when that profile sets
# "schedules": {"requestReviews": true}, and run as the reviewer account:
#
#   ./scripts/as-reviewer.sh -- ./scripts/request-reviews.sh
#
#   ./scripts/request-reviews.sh --dry-run     say what would be requested, request nothing
#
# A profile that sets "requestReviewsOnNewCommits": false (brave-core) gets no request for
# new commits on a PR the reviewer already reviewed; see lib/request_reviews.py.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/lib/load-config.sh"

EXTRA=()
profile="$BOT_PROFILE_DIR/profile.json"
if [ -f "$profile" ] &&
  [ "$(jq -r '.requestReviewsOnNewCommits == false' "$profile" 2>/dev/null)" = "true" ]; then
  EXTRA+=(--no-new-commits)
fi

exec python3 "$SCRIPT_DIR/lib/request_reviews.py" \
  --repo "$BOT_PR_REPO" --reviewer "$REVIEWER_USERNAME" ${EXTRA[@]+"${EXTRA[@]}"} "$@"
