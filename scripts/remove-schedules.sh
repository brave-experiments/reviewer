#!/bin/bash
# Remove this project's cron jobs -- the inverse of sync-schedules.sh.
#
# Strips the crontab block sync-schedules.sh installed for this project, and the
# review block brave-dev-loop used to write for it (cron-blocks.sh), and leaves
# every other line alone: another project's block, and anything written by hand.
#
#   ./scripts/remove-schedules.sh                    remove the review block
#   ./scripts/remove-schedules.sh --print            print the crontab that would remain, touch nothing
#   ./scripts/remove-schedules.sh --instance NAME    only that config's block (`default` is config.json)
#
# With several configs and no --instance, each config's block is removed.

set -e

PRINT_ONLY=false
GROUP=review
INSTANCE_ARG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --print) PRINT_ONLY=true ;;
    --group)
      [ $# -ge 2 ] || { echo "Error: --group needs a value (review or all)." >&2; exit 1; }
      GROUP="$2"
      shift
      ;;
    --instance)
      [ $# -ge 2 ] || { echo "Error: --instance needs a name (or 'default')." >&2; exit 1; }
      INSTANCE_ARG="$2"
      shift
      ;;
    *) echo "Usage: remove-schedules.sh [--print] [--group review|all] [--instance NAME]" >&2; exit 1 ;;
  esac
  shift
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
source "$SCRIPT_DIR/lib/instances.sh"

if [ -n "$INSTANCE_ARG" ]; then
  [ "$INSTANCE_ARG" = default ] && INSTANCE_ARG=""
  export BOT_INSTANCE="$INSTANCE_ARG"
elif [ -z "${BOT_INSTANCE:-}" ] && [ "$(bot_instances | wc -l)" -gt 1 ]; then
  PASS=(--group "$GROUP")
  $PRINT_ONLY && PASS+=(--print)
  FAN_RC=0
  while IFS= read -r NAME; do
    "${BASH_SOURCE[0]}" --instance "$NAME" "${PASS[@]}" || FAN_RC=$?
  done < <(bot_instances)
  exit "$FAN_RC"
fi

source "$SCRIPT_DIR/lib/load-config.sh"
source "$SCRIPT_DIR/lib/cron-blocks.sh"
LABEL=$(bot_instance_label "$BOT_PROJECT_NAME" "$BOT_INSTANCE")

case "$GROUP" in
  review|all) ;;
  *) echo "Error: unknown group '$GROUP' (this repo only has: review)." >&2; exit 1 ;;
esac

EXISTING=$(crontab -l 2>/dev/null || true)

STRIPPED=$(bot_strip_cron_blocks "$LABEL" review <<< "$EXISTING")
CLEANED=$(sed '/^$/N;/^\n$/d' <<< "$STRIPPED")

if $PRINT_ONLY; then
  printf '%s\n' "$CLEANED"
  exit 0
fi

if [ "$CLEANED" = "$(sed '/^$/N;/^\n$/d' <<< "$EXISTING")" ]; then
  echo "No cron jobs installed for $LABEL; crontab left as it was."
  exit 0
fi

# An empty crontab is removed rather than installed as a blank file.
if [ -z "$(tr -d '[:space:]' <<< "$CLEANED")" ]; then
  crontab -r
else
  printf '%s\n' "$CLEANED" | crontab -
fi

echo "Cron jobs removed for $LABEL."
echo "Run 'make schedules' to install them again, or 'crontab -l' for what remains."
