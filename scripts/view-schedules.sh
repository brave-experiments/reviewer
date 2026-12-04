#!/bin/bash
# Display a human-readable summary of this project's scheduled tasks.
#
# Reads the block sync-schedules.sh would install rather than the script that
# installs it: the jobs live in projects/<profile>/schedules.sh, and rendering
# them is the only way to know which file this deployment uses and what the
# lines in it come out as.

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
source "$SCRIPT_DIR/lib/instances.sh"

# `--instance NAME` (or BOT_INSTANCE) shows one config; with several and neither,
# each is shown in turn.
if [ "${1:-}" = "--instance" ] && [ -n "${2:-}" ]; then
  [ "$2" = default ] && BOT_INSTANCE="" || BOT_INSTANCE="$2"
  export BOT_INSTANCE
elif [ -z "${BOT_INSTANCE:-}" ] && [ "$(bot_instances | wc -l)" -gt 1 ]; then
  while IFS= read -r NAME; do
    "${BASH_SOURCE[0]}" --instance "$NAME" || true
  done < <(bot_instances)
  exit 0
fi

source "$SCRIPT_DIR/lib/load-config.sh"

BLOCK=$("$SCRIPT_DIR/sync-schedules.sh" --instance "${BOT_INSTANCE:-default}" --print)
SCHEDULE_FILE=$(sed -n 's/^# Jobs: //p' <<< "$BLOCK" | head -1)

# Colors (disable if not a terminal)
if [ -t 1 ]; then
  BOLD='\033[1m'
  DIM='\033[2m'
  CYAN='\033[36m'
  GREEN='\033[32m'
  RESET='\033[0m'
else
  BOLD='' DIM='' CYAN='' GREEN='' RESET=''
fi

cron_to_human() {
  local min="$1" hour="$2" dom="$3" mon="$4" dow="$5"

  local freq_part=""
  local time_part=""

  # Determine frequency
  if [[ "$dom" != "*" && "$mon" == "*" ]]; then
    freq_part="Monthly (${dom}st)"
  elif [[ "$min" == *","* && "$hour" == "*" ]]; then
    local count
    count=$(echo "$min" | tr ',' '\n' | wc -l | tr -d ' ')
    local interval=$((60 / count))
    freq_part="Every ${interval} min"
  elif [[ "$min" == "*/"* ]]; then
    freq_part="Every ${min#*/} min"
  elif [[ "$hour" == "*/"* ]]; then
    freq_part="Every ${hour#*/}h"
  else
    freq_part="Daily"
  fi

  # Determine times
  if [[ "$hour" != "*" && "$hour" != "*/"* ]]; then
    local times=""
    # Handle comma-separated minutes (shouldn't happen with hours set, but be safe)
    local first_min
    first_min=$(echo "$min" | cut -d',' -f1)
    for h in $(echo "$hour" | tr ',' ' '); do
      times="${times:+$times, }$(printf '%02d:%02d' "$h" "$first_min")"
    done
    time_part="at $times"
  elif [[ "$min" == *","* && "$hour" == "*" ]]; then
    local first_min
    first_min=$(echo "$min" | cut -d',' -f1)
    time_part="at :$(printf '%02d' "$first_min") past each hour"
  fi

  echo "${freq_part}${time_part:+ $time_part}"
}

echo -e "${BOLD}Scheduled Tasks — $(bot_instance_label "$BOT_PROJECT_NAME" "$BOT_INSTANCE")${RESET}"
echo -e "${DIM}Source: ${SCHEDULE_FILE:-projects/default/schedules.sh}${RESET}"
echo ""

comment=""
gate=""

while IFS= read -r line; do
  # Skip the block's own header: markers, the managed-by note, the jobs file,
  # and the environment the jobs run under.
  if [[ "$line" =~ ^(SHELL|PATH)= ]] || [[ "$line" == "# === "* ]] ||
     [[ "$line" == *"do not edit"* ]] || [[ "$line" == "# Jobs: "* ]]; then
    continue
  fi

  # Collect comment lines
  if [[ "$line" =~ ^#\  ]]; then
    local_stripped="${line#\# }"
    if [[ "$local_stripped" == Gate* ]]; then
      gate="$local_stripped"
    elif [ -z "$comment" ]; then
      comment="$local_stripped"
    else
      comment="$comment | $local_stripped"
    fi
    continue
  fi

  # Skip empty lines (reset comment state)
  if [ -z "$line" ]; then
    comment=""
    gate=""
    continue
  fi

  # Parse cron line into 5 schedule fields + command
  if [[ "$line" =~ ^([0-9,*/]+)[[:space:]]+([0-9,*/]+)[[:space:]]+([0-9,*/]+)[[:space:]]+([0-9,*/]+)[[:space:]]+([0-9,*/]+)[[:space:]]+(.*) ]]; then
    cron_min="${BASH_REMATCH[1]}"
    cron_hour="${BASH_REMATCH[2]}"
    cron_dom="${BASH_REMATCH[3]}"
    cron_mon="${BASH_REMATCH[4]}"
    cron_dow="${BASH_REMATCH[5]}"
    command="${BASH_REMATCH[6]}"
  else
    comment=""
    gate=""
    continue
  fi

  # Extract the task name from the command
  task_name=""
  if [[ "$command" == *"request-reviews.sh"* ]]; then
    task_name="request reviews"
  elif [[ "$command" == *"review-requested.sh"* ]]; then
    task_name="review requests"
  elif [[ "$command" == *"review-session.sh"* ]]; then
    task_name="review-prs"
  else
    task_name="(unknown)"
  fi

  # Convert cron schedule to human-readable
  human=$(cron_to_human "$cron_min" "$cron_hour" "$cron_dom" "$cron_mon" "$cron_dow")
  cron_expr="$cron_min $cron_hour $cron_dom $cron_mon $cron_dow"

  # Print the entry
  echo -e "  ${GREEN}$task_name${RESET}"
  echo -e "    ${CYAN}Schedule:${RESET} $human"
  echo -e "    ${CYAN}Cron:${RESET}     ${DIM}$cron_expr${RESET}"
  if [ -n "$gate" ]; then
    echo -e "    ${CYAN}Gate:${RESET}     ${DIM}${gate#Gate check *}${RESET}"
  fi
  if [ -n "$comment" ]; then
    echo -e "    ${CYAN}Note:${RESET}     ${DIM}$comment${RESET}"
  fi
  echo ""

  comment=""
  gate=""
done <<< "$BLOCK"

# Show currently running jobs
# Lock files (with-lock.sh jobs) — try flock; if we can't acquire, it's held
BOT_DIR_ABS="$(cd "$SCRIPT_DIR/.." && pwd)"
LOCK_DIR="$BOT_STATE_DIR"
# The locks this project's jobs actually take, read off the block itself — a
# project that does not run a job has no lock for it to report on.
mapfile -t LOCK_NAMES < <(grep -o 'with-lock\.sh [a-z-]*' <<< "$BLOCK" | awk '{print $2}' | sort -u)

has_running=false

# Check with-lock.sh jobs via lock files
for name in "${LOCK_NAMES[@]}"; do
  lockfile="$LOCK_DIR/.${name}.lock"
  [ -f "$lockfile" ] || continue

  # Try to acquire the lock — if we can't, something is holding it
  if command -v flock >/dev/null 2>&1 && ! ( flock -n 9 ) 9<"$lockfile" 2>/dev/null; then
    if [ "$has_running" = false ]; then
      echo -e "${BOLD}Running Jobs${RESET}"
      has_running=true
    fi

    # Find the with-lock.sh process
    pid=$(ps -eo pid,args | grep "[w]ith-lock\\.sh $name " | head -1 | awk '{print $1}')
    if [ -n "$pid" ]; then
      elapsed=$(ps -o etime= -p "$pid" 2>/dev/null | tr -d ' ')
      echo -e "  ${GREEN}$name${RESET}  running for ${CYAN}${elapsed}${RESET}  (pid $pid)"
    else
      # Lock held but can't find process — find timeout-tree child instead
      pid=$(ps -eo pid,args | grep "[t]imeout-tree.sh.*$name" | head -1 | awk '{print $1}')
      if [ -n "$pid" ]; then
        elapsed=$(ps -o etime= -p "$pid" 2>/dev/null | tr -d ' ')
        echo -e "  ${GREEN}$name${RESET}  running for ${CYAN}${elapsed}${RESET}  (pid $pid)"
      else
        echo -e "  ${GREEN}$name${RESET}  running  ${DIM}(pid unknown)${RESET}"
      fi
    fi
  fi
done

if [ "$has_running" = false ]; then
  echo -e "${BOLD}Running Jobs${RESET}"
  echo -e "  ${DIM}(none)${RESET}"
fi
echo ""
