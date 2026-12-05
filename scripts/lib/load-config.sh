#!/bin/bash
# Shared config loader for reviewer shell scripts.
#
# Usage (from any script):
#   source "$(dirname "${BASH_SOURCE[0]}")/lib/load-config.sh"
#
# Exports:
#   BOT_PROJECT_NAME, BOT_ORG, BOT_PR_REPO, BOT_ISSUE_REPO, BOT_DEFAULT_BRANCH,
#   BOT_PROFILE, BOT_PROFILE_DIR,
#   REVIEWER_USERNAME (reviewer.username, required: the one GitHub account the
#   scheduled jobs act as), REVIEWER_GH_CONFIG_DIR (its gh config directory),
#   REVIEWER_AGENT (reviewer.agent: claude | bravebot; the agent scheduled reviews run),
#   REVIEWER_CLAUDE_BIN, REVIEWER_BRAVEBOT_BIN, REVIEWER_BRAVEBOT_MODEL
#   (reviewer.bravebotModel), BOT_REVIEW_MODEL (BOT_REVIEW_MODEL in the environment,
#   else reviewer.claudeModel, else sonnet), BOT_AGENT_TOOLS, BOT_BP_DOCS_DIR,
#   BOT_TARGET_REPO_DIR (absolute; prefer over the raw BOT_TARGET_REPO_PATH)
#   REVIEWER_DETECT_MODEL, REVIEWER_VALIDATE_MODEL (the model of the detect and of the
#   validate pass of /review-prs: the environment, else the running agent's
#   <agent>DetectModel / <agent>ValidateModel; empty means the agent file's own, sonnet
#   and opus) and REVIEWER_DETECT_AGENT, REVIEWER_VALIDATE_AGENT (the subagent type
#   each pass launches: review-prs-detect / review-prs-validate, or that config's own
#   copy with the model set, written by bot_write_pass_agents in review-agent.sh)
#   BOT_INSTANCE (named config in force, empty for config.json) and BOT_STATE_DIR
#   (where that config keeps its cache, locks and attempt counts)
#
# Also provides:
#   bot_config '.some.jq.path'  — raw jq query against the config file

BOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$BOT_DIR/scripts/lib/instances.sh"
source "$BOT_DIR/scripts/lib/models.sh"

# BOT_INSTANCE picks a named config (config.<name>.json) and its own state
# directory; unset is the default config.json and .ignore/, as it always was.
# A named instance never falls back to another config: a typo would otherwise
# run the job as a different account.
BOT_INSTANCE="${BOT_INSTANCE:-}"
if [ -n "$BOT_INSTANCE" ]; then
  if _why=$(bot_instance_error "$BOT_INSTANCE"); then
    BOT_CONFIG_FILE="$(bot_instance_config "$BOT_INSTANCE")"
    if [ ! -f "$BOT_CONFIG_FILE" ]; then
      echo "Error: BOT_INSTANCE=$BOT_INSTANCE but $BOT_CONFIG_FILE does not exist. Run 'make setup' to add it." >&2
      return 1 2>/dev/null || exit 1
    fi
  else
    echo "Error: BOT_INSTANCE: $_why" >&2
    return 1 2>/dev/null || exit 1
  fi
else
  BOT_CONFIG_FILE="$BOT_DIR/config.json"
  if [ ! -f "$BOT_CONFIG_FILE" ]; then
    BOT_CONFIG_FILE="$BOT_DIR/config.example.json"
  fi
fi
BOT_STATE_DIR="$(bot_instance_state_dir "$BOT_INSTANCE")"

if [ ! -f "$BOT_CONFIG_FILE" ]; then
  echo "Error: No config.json or config.example.json found in $BOT_DIR" >&2
  return 1 2>/dev/null || exit 1
fi

bot_config() {
  jq -r "$1 // empty" "$BOT_CONFIG_FILE"
}

# Boolean-safe read. jq's `//` yields the right-hand side when the left is
# null *or false*, so bot_config on a `false` value returns empty and every
# caller falls through to its default — silently inverting the setting.
# Prints "true"/"false", or nothing when the key is genuinely absent.
bot_config_bool() {
  jq -r "if $1 == null then empty else ($1 | tostring) end" "$BOT_CONFIG_FILE"
}

# Resolve bestPractices.docsDir to an absolute directory. Stored relative to
# this directory, but parent-relative values exist in the wild, so both bases
# are tried.
resolve_docs_dir() {
  local path="$1"
  [ -z "$path" ] && return 0

  if [[ "$path" = /* ]]; then
    printf '%s\n' "$path"
    return 0
  fi

  local bot_base parent_base
  bot_base="$BOT_DIR/$path"
  parent_base="$(dirname "$BOT_DIR")/$path"

  if [ -d "$bot_base" ]; then
    (cd "$bot_base" && pwd)
  elif [ -d "$parent_base" ]; then
    (cd "$parent_base" && pwd)
  else
    printf '%s\n' "$bot_base"
  fi
}

# Resolve project.targetRepoPath to an absolute directory.
#
# The path may be relative to this directory or to its *parent* ("src/brave"
# versus "../src/brave"). Both spellings are in the wild, so try both bases and
# use whichever one is actually a git repo. Absolute paths are used as-is.
resolve_target_repo() {
  local path="$1"
  [ -z "$path" ] && return 0

  if [[ "$path" = /* ]]; then
    printf '%s\n' "$path"
    return 0
  fi

  local bot_base parent_base
  bot_base="$BOT_DIR/$path"
  parent_base="$(dirname "$BOT_DIR")/$path"

  if [ -e "$bot_base/.git" ]; then
    (cd "$bot_base" && pwd)
  elif [ -e "$parent_base/.git" ]; then
    (cd "$parent_base" && pwd)
  else
    # Neither exists — return the documented base so errors name a sane path.
    printf '%s\n' "$bot_base"
  fi
}

BOT_PROJECT_NAME=$(bot_config '.project.name')
BOT_ORG=$(bot_config '.project.org')
BOT_PR_REPO=$(bot_config '.project.prRepository')
BOT_ISSUE_REPO=$(bot_config '.project.issueRepository')
BOT_DEFAULT_BRANCH=$(bot_config '.project.defaultBranch')
BOT_TARGET_REPO_PATH=$(bot_config '.project.targetRepoPath')
# Which projects/<name>/ supplies the review rules. Absent means the generic one.
BOT_PROFILE_CONFIGURED=$(bot_config '.project.profile')
BOT_PROFILE="${BOT_PROFILE_CONFIGURED:-default}"
BOT_PROFILE_DIR="$BOT_DIR/projects/$BOT_PROFILE"

# The account every scheduled job acts as (scripts/as-reviewer.sh), and the login
# the review-request queue and the ping queue are asked about. Required. Its gh
# login lives in a config directory of its own, under ~/.config unless
# config.json says otherwise, so it never enters the machine owner's gh config.
REVIEWER_USERNAME=$(bot_config '.reviewer.username')
REVIEWER_GH_CONFIG_DIR=$(bot_config '.reviewer.ghConfigDir')
if [ -n "$REVIEWER_USERNAME" ] && [ -z "$REVIEWER_GH_CONFIG_DIR" ]; then
  REVIEWER_GH_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/gh-$REVIEWER_USERNAME"
fi

REVIEWER_CLAUDE_BIN=$(bot_config '.reviewer.claudeBin')

# --allowedTools for an unattended agent session. Every caller uses this one
# value: a job started with a shorter list than the crontab's fails somewhere
# mid-session, on whichever tool the skill reaches for last.
BOT_AGENT_TOOLS="Bash,Read,Glob,Grep,Write,Edit,Task,WebFetch"

# Model for a /review-prs session, sweep or review request alike, when claude runs
# it. The session only runs scripts and launches subagents that pick their own
# model, so it needs no Opus; on a large sweep its own context is re-read on every
# turn. BOT_REVIEW_MODEL in the environment wins, then this config's
# reviewer.claudeModel (set by `make setup`, so each instance has its own), then sonnet.
REVIEWER_CLAUDE_MODEL=$(bot_config '.reviewer.claudeModel')
BOT_REVIEW_MODEL="${BOT_REVIEW_MODEL:-${REVIEWER_CLAUDE_MODEL:-sonnet}}"

# Agent for a scheduled /review-prs session or ping reply. REVIEWER_AGENT in
# the environment wins over reviewer.agent. See scripts/lib/review-agent.sh.
_REVIEWER_AGENT_ENV="${REVIEWER_AGENT:-}"
REVIEWER_AGENT=$(bot_config '.reviewer.agent')
if [ -n "$_REVIEWER_AGENT_ENV" ]; then
  REVIEWER_AGENT="$_REVIEWER_AGENT_ENV"
fi
unset _REVIEWER_AGENT_ENV
REVIEWER_AGENT="${REVIEWER_AGENT:-claude}"

BOT_BP_DOCS_DIR=$(bot_config '.bestPractices.docsDir')

# Absolute paths. Prefer these over the raw (base-ambiguous) config values.
BOT_TARGET_REPO_DIR=$(resolve_target_repo "$BOT_TARGET_REPO_PATH")
BOT_BP_DOCS_DIR_ABS=$(resolve_docs_dir "$BOT_BP_DOCS_DIR")

# Validate required fields
_missing=""
[ -z "$BOT_PROJECT_NAME" ] && _missing="$_missing project.name"
[ -z "$BOT_ORG" ] && _missing="$_missing project.org"
[ -z "$BOT_PR_REPO" ] && _missing="$_missing project.prRepository"
[ -z "$BOT_ISSUE_REPO" ] && _missing="$_missing project.issueRepository"
[ -z "$REVIEWER_USERNAME" ] && _missing="$_missing reviewer.username"
if [ -n "$_missing" ]; then
  echo "Error: Missing required config values in $BOT_CONFIG_FILE:$_missing" >&2
  echo "  Run 'make setup' or edit config.json directly." >&2
  return 1 2>/dev/null || exit 1
fi

# A model name is written into crontab lines and command lines, so one that is not
# shaped like a model name stops the job rather than reach a shell.
REVIEWER_BRAVEBOT_MODEL_CONFIGURED=$(bot_config '.reviewer.bravebotModel')

# The model of each pass of /review-prs, for the agent in force: the environment, else
# that agent's own key (a config can hold both agents' models, so switching reviewer.agent
# finds them), else none, which leaves the pass on the model its agent file names. The
# subagent type each pass launches is the shared one, or this config's copy of it when a
# model is set (the shared files are checked in, and a second config must not change them).
_pass_prefix=claude
[ "$REVIEWER_AGENT" = bravebot ] && _pass_prefix=bravebot
if [ -z "${REVIEWER_DETECT_MODEL:-}" ]; then
  REVIEWER_DETECT_MODEL=$(bot_config ".reviewer.${_pass_prefix}DetectModel")
fi
if [ -z "${REVIEWER_VALIDATE_MODEL:-}" ]; then
  REVIEWER_VALIDATE_MODEL=$(bot_config ".reviewer.${_pass_prefix}ValidateModel")
fi
unset _pass_prefix
REVIEWER_DETECT_MODEL="${REVIEWER_DETECT_MODEL:-}"
REVIEWER_VALIDATE_MODEL="${REVIEWER_VALIDATE_MODEL:-}"
REVIEWER_DETECT_AGENT=review-prs-detect
REVIEWER_VALIDATE_AGENT=review-prs-validate
[ -n "$REVIEWER_DETECT_MODEL" ] && REVIEWER_DETECT_AGENT="review-prs-detect-${BOT_INSTANCE:-default}"
[ -n "$REVIEWER_VALIDATE_MODEL" ] && REVIEWER_VALIDATE_AGENT="review-prs-validate-${BOT_INSTANCE:-default}"

for _model in "$BOT_REVIEW_MODEL" "$REVIEWER_BRAVEBOT_MODEL_CONFIGURED" "${REVIEWER_BRAVEBOT_MODEL:-}" \
    "$REVIEWER_DETECT_MODEL" "$REVIEWER_VALIDATE_MODEL"; do
  if [ -n "$_model" ] && ! bot_model_name_ok "$_model"; then
    echo "Error: '$_model' is not a usable model name (letters, digits and . _ : / @ + - only); see the reviewer.*Model keys in $BOT_CONFIG_FILE." >&2
    return 1 2>/dev/null || exit 1
  fi
done
unset _model REVIEWER_BRAVEBOT_MODEL_CONFIGURED

# Fall back to 'claude' if claudeBin is not set
if [ -z "$REVIEWER_CLAUDE_BIN" ]; then
  REVIEWER_CLAUDE_BIN="$(which claude 2>/dev/null || echo "claude")"
fi

# bravebot's binary and model come from the environment or from
# reviewer.bravebotBin / reviewer.bravebotModel (written by `make setup`, because
# cron's PATH has no nvm directory for `which` to find it in).
if [ -z "${REVIEWER_BRAVEBOT_BIN:-}" ]; then
  REVIEWER_BRAVEBOT_BIN=$(bot_config '.reviewer.bravebotBin')
fi
if [ -z "${REVIEWER_BRAVEBOT_BIN:-}" ]; then
  REVIEWER_BRAVEBOT_BIN="$(which bravebot 2>/dev/null || echo "bravebot")"
fi
if [ -z "${REVIEWER_BRAVEBOT_MODEL:-}" ]; then
  REVIEWER_BRAVEBOT_MODEL=$(bot_config '.reviewer.bravebotModel')
fi
REVIEWER_BRAVEBOT_MODEL="${REVIEWER_BRAVEBOT_MODEL:-}"

export BOT_DIR BOT_CONFIG_FILE BOT_INSTANCE BOT_STATE_DIR
export BOT_PROJECT_NAME BOT_ORG BOT_PR_REPO BOT_ISSUE_REPO BOT_DEFAULT_BRANCH BOT_TARGET_REPO_PATH BOT_TARGET_REPO_DIR
export BOT_PROFILE BOT_PROFILE_DIR
export REVIEWER_USERNAME REVIEWER_GH_CONFIG_DIR
export REVIEWER_CLAUDE_BIN REVIEWER_AGENT REVIEWER_CLAUDE_MODEL
export REVIEWER_BRAVEBOT_MODEL REVIEWER_BRAVEBOT_BIN
export BOT_AGENT_TOOLS BOT_REVIEW_MODEL
export REVIEWER_DETECT_MODEL REVIEWER_VALIDATE_MODEL REVIEWER_DETECT_AGENT REVIEWER_VALIDATE_AGENT
export BOT_BP_DOCS_DIR BOT_BP_DOCS_DIR_ABS
