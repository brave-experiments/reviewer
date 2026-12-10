#!/bin/bash
# One phase of a /review-prs run, for a caller that runs the phases as separate
# steps, as the review recipe does, instead of through review-session.sh.
#
#   review-phase.sh prepare -- <prepare-review.py args>
#   review-phase.sh select  --work-dir <dir>
#   review-phase.sh session [--model <model>] --work-dir <dir>
#   review-phase.sh collect --work-dir <dir>
#   review-phase.sh cleanup --work-dir <dir>
#
# Each phase is what review-session.sh runs at that point, under the same
# config and with the same environment, so it is meant to run as the reviewer,
# under as-reviewer.sh:
#
#   prepare  links the agents, writes the configured pass agents, and runs
#            prepare-review.py; its stdout is the pointer to the work directory.
#   select   runs select-candidates.py for a run in which no PR needs a model.
#   session  runs the confined agent session of steps 2-5, with no GitHub token.
#   collect  runs collect-results.py, the only phase that writes to GitHub or
#            advances the reviewed state, with --auto when the manifest says so.
#   cleanup  removes the run's worktrees, which collect does too. A run that
#            never collects calls it so that they do not stay on disk.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/lib/load-config.sh"
source "$SCRIPT_DIR/lib/review-agent.sh"

SKILL_DIR="${REVIEW_PRS_SKILL_DIR:-$BOT_DIR/.claude/skills/review-prs}"

usage() {
  echo "Usage: review-phase.sh prepare -- <prepare-review.py args>" >&2
  echo "       review-phase.sh select|session|collect|cleanup --work-dir <dir> [--model <model>]" >&2
  exit 2
}

[ $# -gt 0 ] || usage
PHASE="$1"
shift

if [ "$PHASE" = prepare ]; then
  [ "${1:-}" = "--" ] && shift
  bot_link_agents
  bot_write_pass_agents
  exec python3 "$SKILL_DIR/prepare-review.py" "$@"
fi

MODEL="$BOT_REVIEW_MODEL"
WORK_DIR=""
while [ $# -gt 0 ]; do
  case "$1" in
    --model) MODEL="${2:-}"; shift 2 ;;
    --work-dir) WORK_DIR="${2:-}"; shift 2 ;;
    *) usage ;;
  esac
done
if [ -z "$WORK_DIR" ] || [ ! -f "$WORK_DIR/manifest.json" ]; then
  echo "review-phase.sh $PHASE: '$WORK_DIR' is not a work directory with a manifest.json." >&2
  exit 2
fi

case "$PHASE" in
  select)
    exec python3 "$SKILL_DIR/select-candidates.py" --work-dir "$WORK_DIR" >/dev/null
    ;;

  session)
    # An empty gh config directory as well as no token: gh falls back to its default
    # config directory, which holds the machine owner's login.
    NO_GH=$(mktemp -d)
    REVIEWER_AGENT_TMP=""
    trap 'rm -rf "$NO_GH" "$REVIEWER_AGENT_TMP"' EXIT

    SETTINGS=$(python3 "$SCRIPT_DIR/review-session-settings.py" --work-dir "$WORK_DIR" \
      ${REVIEWER_GH_CONFIG_DIR:+--deny-read "$REVIEWER_GH_CONFIG_DIR"} \
      ${GH_CONFIG_DIR:+--deny-read "$GH_CONFIG_DIR"}) || exit 1

    bot_review_agent_cmd review "/review-prs --work-dir $WORK_DIR" "$MODEL" "$SETTINGS" "$WORK_DIR" || exit 1

    RC=0
    (
      cd "$BOT_DIR" || exit 1
      exec env -u GH_TOKEN -u GITHUB_TOKEN -u GH_ENTERPRISE_TOKEN -u GITHUB_ENTERPRISE_TOKEN \
        GH_CONFIG_DIR="$NO_GH" \
        "${REVIEWER_AGENT_CMD[@]}" </dev/null
    ) || RC=$?
    [ "$RC" -eq 0 ] || echo "The review session exited $RC." >&2
    if [ "$RC" -eq 4 ] && [ "${REVIEWER_AGENT:-claude}" = "bravebot" ]; then
      echo "bravebot refused a call the rules do not allow (BB1004); not a failed review." >&2
      RC=0
    fi
    exit "$RC"
    ;;

  collect)
    AUTO=()
    [ "$(jq -r '.auto_mode' "$WORK_DIR/manifest.json")" = "true" ] && AUTO=(--auto)
    exec python3 "$SKILL_DIR/collect-results.py" --work-dir "$WORK_DIR" "${AUTO[@]}"
    ;;

  cleanup)
    TARGET=$(jq -r '.target_repo_path // empty' "$WORK_DIR/manifest.json")
    [ -n "$TARGET" ] || exit 0
    while IFS= read -r tree; do
      [ -d "$tree" ] || continue
      if git -C "$TARGET" worktree remove "$tree" --force; then
        echo "Removed worktree: $tree" >&2
      else
        echo "WARNING: failed to remove worktree $tree" >&2
      fi
    done < <(jq -r '.prs[]?.worktree_path // empty' "$WORK_DIR/manifest.json")
    exit 0
    ;;

  *) usage ;;
esac
