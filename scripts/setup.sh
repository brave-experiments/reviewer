#!/bin/bash
# Setup script for reviewer (it also asks which model the config's agent uses)
# Fully idempotent — safe to re-run at any time.
# Creates config.json, .envrc, the org-members cache and the dev virtualenv, links agents/
# into each agent tool's discovery directories, checks the reviewer's gh login, and offers to install the cron jobs.
# Never overwrites an existing file without an explicit confirmation.

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BOT_DIR="$PROJECT_ROOT"
source "$SCRIPT_DIR/lib/instances.sh"
source "$SCRIPT_DIR/lib/models.sh"

# Which config this run sets up. config.json is the default; config.<name>.json is
# a named one, with its own reviewer account and its own state (see
# lib/instances.sh). `--instance NAME` (or `--instance default`) names it up
# front; otherwise a terminal run gets a menu below.
SETUP_INSTANCE="${BOT_INSTANCE:-}"
INSTANCE_GIVEN=false
[ -n "$SETUP_INSTANCE" ] && INSTANCE_GIVEN=true
while [ $# -gt 0 ]; do
  case "$1" in
    --instance)
      [ $# -ge 2 ] || { echo "Error: --instance needs a name (or 'default')." >&2; exit 1; }
      SETUP_INSTANCE="$2"
      [ "$SETUP_INSTANCE" = default ] && SETUP_INSTANCE=""
      INSTANCE_GIVEN=true
      shift
      ;;
    *) echo "Usage: setup.sh [--instance NAME|default]" >&2; exit 1 ;;
  esac
  shift
done
if [ -n "$SETUP_INSTANCE" ] && ! WHY=$(bot_instance_error "$SETUP_INSTANCE"); then
  echo "Error: $WHY" >&2
  exit 1
fi

echo "==================================="
echo "  Reviewer Setup"
echo "==================================="
echo ""

# A new config starts from the answers of an existing one (the same repo,
# usually), except the reviewer account, which is the point of having a second.
SEED_FILE=""

# Several configs can live in one checkout. Pick the one to change, or add one.
# Enter takes the first, which is what a lone config.json always got.
choose_config() {
  local names=() n f i=1 count choice new_name
  while IFS= read -r n; do names+=("$n"); done < <(bot_instances)
  count=${#names[@]}
  [ "$count" -gt 0 ] || return 0

  echo "Configs in this checkout:"
  for n in "${names[@]}"; do
    f=$(bot_instance_config "$([ "$n" = default ] && echo "" || echo "$n")")
    echo "  $i) $n — $(jq -r '"\(.project.prRepository // "?") as \(.reviewer.username // "?")"' "$f" 2>/dev/null || echo '?')"
    i=$((i + 1))
  done
  echo "  $i) Add a new config"
  echo ""
  while true; do
    read -p "Which one? [1]: " choice
    choice="${choice:-1}"
    if [[ "$choice" =~ ^[0-9]+$ ]] && [ "$choice" -ge 1 ] && [ "$choice" -le "$i" ]; then
      break
    fi
    echo "  ⚠️  Enter a number from 1 to $i."
  done

  if [ "$choice" -lt "$i" ]; then
    SETUP_INSTANCE="${names[$((choice - 1))]}"
    [ "$SETUP_INSTANCE" = default ] && SETUP_INSTANCE=""
    echo ""
    return 0
  fi

  while true; do
    read -p "Name for the new config (e.g. a team or the account): " new_name
    if ! WHY=$(bot_instance_error "$new_name"); then
      echo "  ⚠️  $WHY"
    elif [ -f "$(bot_instance_config "$new_name")" ]; then
      echo "  ⚠️  config.$new_name.json already exists; pick it from the list instead."
    else
      break
    fi
  done
  SETUP_INSTANCE="$new_name"
  # Defaults for the new one come from the first config that exists.
  SEED_FILE=$(bot_instance_config "$([ "${names[0]}" = default ] && echo "" || echo "${names[0]}")")
  echo ""
  echo "  Answers default to ${SEED_FILE##*/}'s. A named config only works in git worktrees:"
  echo "  it never syncs or resets the shared checkout (the default config does)."
  echo ""
}

if ! $INSTANCE_GIVEN && [ -t 0 ]; then
  choose_config
fi

export BOT_INSTANCE="$SETUP_INSTANCE"
CONFIG_FILE="$(bot_instance_config "$SETUP_INSTANCE")"
CONFIG_NAME="${CONFIG_FILE##*/}"

# A named config asks for a minute offset too, so its schedules do not fire on
# the minutes the default config's do. Seeded below from an existing value.

# ─── Step 1: config.json ─────────────────────────────────────────────────────

if [ -f "$CONFIG_FILE" ]; then
  echo "✓ $CONFIG_NAME found — reconfiguring with current values as defaults"
  echo ""
else
  if [ ! -t 0 ]; then
    echo "Error: No $CONFIG_NAME found and no interactive terminal available."
    echo "  Either run setup.sh directly from a terminal, or create $CONFIG_NAME first:"
    echo "    cp config.example.json $CONFIG_NAME        # then edit with your values"
    exit 1
  fi
  echo "No $CONFIG_NAME found — starting setup wizard."
  echo ""
fi

# Load previous values if config exists (for use as defaults). A new config reads
# the seed's instead, minus the reviewer account.
PREV_SOURCE="$CONFIG_FILE"
[ -f "$PREV_SOURCE" ] || PREV_SOURCE="$SEED_FILE"
if [ -n "$PREV_SOURCE" ] && [ -f "$PREV_SOURCE" ]; then
  _prev() { jq -r "$1 // empty" "$PREV_SOURCE" 2>/dev/null; }
  PREV_PR_REPO=$(_prev '.project.prRepository')
  PREV_DEFAULT_BRANCH=$(_prev '.project.defaultBranch')
  PREV_ISSUE_REPO=$(_prev '.project.issueRepository')
  PREV_TARGET_REPO=$(_prev '.project.targetRepoPath')
  PREV_PROFILE=$(_prev '.project.profile')
  PREV_REVIEWER_USER=$(_prev '.reviewer.username')
  PREV_REVIEWER_DIR=$(_prev '.reviewer.ghConfigDir')
  PREV_REVIEW_AGENT=$(_prev '.reviewer.agent')
  PREV_BRAVEBOT_BIN=$(_prev '.reviewer.bravebotBin')
  PREV_CLAUDE_MODEL=$(_prev '.reviewer.claudeModel')
  PREV_BRAVEBOT_MODEL=$(_prev '.reviewer.bravebotModel')
  PREV_CLAUDE_DETECT_MODEL=$(_prev '.reviewer.claudeDetectModel')
  PREV_CLAUDE_VALIDATE_MODEL=$(_prev '.reviewer.claudeValidateModel')
  PREV_BRAVEBOT_DETECT_MODEL=$(_prev '.reviewer.bravebotDetectModel')
  PREV_BRAVEBOT_VALIDATE_MODEL=$(_prev '.reviewer.bravebotValidateModel')
  PREV_MINUTE_OFFSET=$(_prev '.schedules.minuteOffset')
  # Seeded from another config: keep the repo answers, but never default to its
  # reviewer account (or its login directory); the second bot is a different one.
  if [ ! -f "$CONFIG_FILE" ]; then
    PREV_REVIEWER_USER=""
    PREV_REVIEWER_DIR=""
    PREV_MINUTE_OFFSET=""
  fi
fi

prompt_required() {
  local var_name="$1" prompt_text="$2" default="$3" value=""
  while [ -z "$value" ]; do
    if [ -n "$default" ]; then
      read -p "$prompt_text[$default]: " value
      value="${value:-$default}"
    else
      read -p "$prompt_text" value
    fi
    if [ -z "$value" ]; then
      echo "  ⚠️  This field is required."
    fi
  done
  eval "$var_name=\$value"
}

# Re-asks until the answer is one of the words given. Blank takes the default.
prompt_choice() {
  local var_name="$1" prompt_text="$2" default="$3" allowed=" $4 " value=""
  while true; do
    read -p "$prompt_text [$default]: " value
    value="$(tr '[:upper:]' '[:lower:]' <<< "${value:-$default}")"
    case "$allowed" in
      *" $value "*) break ;;
    esac
    echo "  ⚠️  Choose one of:${allowed}"
  done
  eval "$var_name=\$value"
}

if [ -t 0 ]; then
  echo "─── Reviewed Project ───"
  prompt_required CFG_PR_REPO "Repo whose pull requests are reviewed (owner/repo): " "$PREV_PR_REPO"
  read -p "Default branch for ${CFG_PR_REPO} [${PREV_DEFAULT_BRANCH:-master}]: " CFG_DEFAULT_BRANCH
  CFG_DEFAULT_BRANCH="${CFG_DEFAULT_BRANCH:-${PREV_DEFAULT_BRANCH:-master}}"
  read -p "Repo where best-practice proposals are filed as issues (owner/repo) [${PREV_ISSUE_REPO:-$CFG_PR_REPO}]: " CFG_ISSUE_REPO
  CFG_ISSUE_REPO="${CFG_ISSUE_REPO:-${PREV_ISSUE_REPO:-$CFG_PR_REPO}}"

  CFG_ORG="${CFG_PR_REPO%%/*}"
  CFG_PROJECT_NAME="${CFG_PR_REPO##*/}"

  echo ""
  echo "─── Local Checkout of the Reviewed Project ───"
  echo "Path to a clone of ${CFG_PR_REPO}. Reviews read PR head commits through git"
  echo "worktrees of it, and its docs/best-practices are the rules PRs are checked against."
  echo "Relative to this directory ($PROJECT_ROOT) or absolute."
  prompt_required CFG_TARGET_REPO "Checkout path (e.g. ../src/brave, /abs/path/to/repo): " "$PREV_TARGET_REPO"

  echo ""
  echo "─── Project Profile ───"
  echo "Which projects/<name>/ supplies the review rules: label sets, UI paths and"
  echo "the project guidance the reviewers read. 'default' is the generic profile."
  if [ -n "$PREV_PROFILE" ]; then
    DEFAULT_CFG_PROFILE="$PREV_PROFILE"
  elif [ -f "$PROJECT_ROOT/projects/$CFG_PROJECT_NAME/profile.json" ]; then
    DEFAULT_CFG_PROFILE="$CFG_PROJECT_NAME"
  else
    DEFAULT_CFG_PROFILE="default"
  fi
  read -p "Profile [$DEFAULT_CFG_PROFILE]: " CFG_PROFILE
  CFG_PROFILE="${CFG_PROFILE:-$DEFAULT_CFG_PROFILE}"
  if [ ! -f "$PROJECT_ROOT/projects/$CFG_PROFILE/profile.json" ]; then
    echo "  ⚠️  projects/$CFG_PROFILE/profile.json does not exist — reviews fall back"
    echo "     to the generic profile until you create it."
  fi

  echo ""
  echo "─── Reviewer Account ───"
  echo "Every scheduled job acts as one dedicated GitHub account, which must not be the"
  echo "author of the PRs it reviews (GitHub does not let an account approve its own PR)."
  echo "Its gh login is kept in its own directory under ~/.config, apart from your own"
  echo "gh config. See docs/reviewer-account.md."
  echo ""
  while true; do
    prompt_required CFG_REVIEWER_USER "Reviewer GitHub username: " "$PREV_REVIEWER_USER"
    if [[ "$CFG_REVIEWER_USER" =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?$ ]]; then
      break
    fi
    echo "  ⚠️  '$CFG_REVIEWER_USER' is not a GitHub username."
    PREV_REVIEWER_USER=""
  done
  CFG_REVIEWER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/gh-$CFG_REVIEWER_USER"
  if [ "$CFG_REVIEWER_USER" = "${PREV_REVIEWER_USER:-}" ] && [ -n "${PREV_REVIEWER_DIR:-}" ]; then
    CFG_REVIEWER_DIR="$PREV_REVIEWER_DIR"
  fi
  echo "  gh login for $CFG_REVIEWER_USER: $CFG_REVIEWER_DIR"

  echo ""
  echo "─── Agent ───"
  echo "Which agent runs the scheduled reviews, review requests and ping replies:"
  echo "claude | bravebot. See docs/review-agents.md for how each is confined."
  echo ""
  prompt_choice CFG_REVIEW_AGENT "Agent for scheduled reviews" "${PREV_REVIEW_AGENT:-claude}" "claude bravebot"

  # bravebot is a node script that lives under nvm for most people, and cron's PATH
  # has no nvm directory. Its absolute path is stored so no job has to find it.
  CFG_BRAVEBOT_BIN="${PREV_BRAVEBOT_BIN:-}"
  if [ "$CFG_REVIEW_AGENT" = "bravebot" ]; then
    DEFAULT_BRAVEBOT_BIN="${PREV_BRAVEBOT_BIN:-$(command -v bravebot 2>/dev/null || true)}"
    while true; do
      if [ -n "$DEFAULT_BRAVEBOT_BIN" ]; then
        read -p "Path to the bravebot binary [$DEFAULT_BRAVEBOT_BIN]: " CFG_BRAVEBOT_BIN
        CFG_BRAVEBOT_BIN="${CFG_BRAVEBOT_BIN:-$DEFAULT_BRAVEBOT_BIN}"
      else
        read -p "Path to the bravebot binary (not on PATH): " CFG_BRAVEBOT_BIN
      fi
      if [ -n "$CFG_BRAVEBOT_BIN" ] && [ -x "$CFG_BRAVEBOT_BIN" ] && [[ "$CFG_BRAVEBOT_BIN" = /* ]]; then
        break
      fi
      echo "  ⚠️  Give the absolute path of an executable file."
      DEFAULT_BRAVEBOT_BIN=""
    done
  fi

  # The model is per config, so a second reviewer account can run on another model.
  # It is the agent's own: reviewer.claudeModel for claude (the --model of every
  # scheduled session), reviewer.bravebotModel for bravebot (--model, or none to
  # leave it to bravebot's own settings). The other agent's choice is carried forward.
  echo ""
  echo "─── Model ───"
  echo "Which model the $CFG_REVIEW_AGENT agent uses for this config's scheduled reviews, review"
  echo "requests and ping replies. Each config has its own, so two reviewer accounts can differ."
  echo ""
  if [ "$CFG_REVIEW_AGENT" = "bravebot" ]; then
    CFG_MODEL_KEY=bravebotModel
    bot_pick_model CFG_MODEL_VALUE bravebot "${PREV_BRAVEBOT_MODEL:-}"
  else
    CFG_MODEL_KEY=claudeModel
    bot_pick_model CFG_MODEL_VALUE claude "${PREV_CLAUDE_MODEL:-}"
  fi

  # The session above only runs scripts and launches the two passes of /review-prs:
  # detect (finds candidate findings in the diff) and validate (proves each one against
  # the source). Each pass has its own model, per config. Left unset a pass runs on the
  # model its agent file names (sonnet for detect, opus for validate), as it always did.
  echo ""
  echo "─── Review passes ───"
  echo "/review-prs runs two passes: detect finds candidate findings in a PR's diff, and"
  echo "validate checks each one against the source and keeps what it can prove. Each can"
  echo "run on its own model for this config."
  echo ""
  if [ "$CFG_REVIEW_AGENT" = "bravebot" ]; then
    CFG_DETECT_KEY=bravebotDetectModel
    CFG_VALIDATE_KEY=bravebotValidateModel
    bot_pick_model CFG_DETECT_VALUE bravebot "${PREV_BRAVEBOT_DETECT_MODEL:-}" detect
    echo ""
    bot_pick_model CFG_VALIDATE_VALUE bravebot "${PREV_BRAVEBOT_VALIDATE_MODEL:-}" validate
  else
    CFG_DETECT_KEY=claudeDetectModel
    CFG_VALIDATE_KEY=claudeValidateModel
    bot_pick_model CFG_DETECT_VALUE claude "${PREV_CLAUDE_DETECT_MODEL:-}" detect
    echo ""
    bot_pick_model CFG_VALIDATE_VALUE claude "${PREV_CLAUDE_VALIDATE_MODEL:-}" validate
  fi

  # Values go through the environment, not argv or string interpolation, so no
  # user input can be read as JSON or as shell.
  CFG_MINUTE_OFFSET="${PREV_MINUTE_OFFSET:-0}"
  if [ -n "$SETUP_INSTANCE" ]; then
    echo ""
    echo "─── Schedule Offset ───"
    echo "Minutes added to every job's minute so this config's polls do not land on the"
    echo "same minutes as another config's (0–59; 0 leaves the profile's times as they are)."
    while true; do
      read -p "Minute offset [${PREV_MINUTE_OFFSET:-7}]: " CFG_MINUTE_OFFSET
      CFG_MINUTE_OFFSET="${CFG_MINUTE_OFFSET:-${PREV_MINUTE_OFFSET:-7}}"
      if [[ "$CFG_MINUTE_OFFSET" =~ ^[0-9]+$ ]] && [ "$CFG_MINUTE_OFFSET" -le 59 ]; then
        break
      fi
      echo "  ⚠️  Enter a whole number from 0 to 59."
    done
  fi

  CFG_MINUTE_OFFSET="$CFG_MINUTE_OFFSET" \
  CFG_PROJECT_NAME="$CFG_PROJECT_NAME" \
  CFG_ORG="$CFG_ORG" \
  CFG_PR_REPO="$CFG_PR_REPO" \
  CFG_ISSUE_REPO="$CFG_ISSUE_REPO" \
  CFG_DEFAULT_BRANCH="$CFG_DEFAULT_BRANCH" \
  CFG_TARGET_REPO="$CFG_TARGET_REPO" \
  CFG_PROFILE="${CFG_PROFILE:-default}" \
  CFG_REVIEWER_USER="$CFG_REVIEWER_USER" \
  CFG_REVIEWER_DIR="$CFG_REVIEWER_DIR" \
  CFG_REVIEW_AGENT="$CFG_REVIEW_AGENT" \
  CFG_BRAVEBOT_BIN="$CFG_BRAVEBOT_BIN" \
  CFG_MODEL_KEY="$CFG_MODEL_KEY" \
  CFG_MODEL_VALUE="$CFG_MODEL_VALUE" \
  CFG_DETECT_KEY="$CFG_DETECT_KEY" \
  CFG_DETECT_VALUE="$CFG_DETECT_VALUE" \
  CFG_VALIDATE_KEY="$CFG_VALIDATE_KEY" \
  CFG_VALIDATE_VALUE="$CFG_VALIDATE_VALUE" \
  CONFIG_FILE="$CONFIG_FILE" \
  BOT_ROOT="$PROJECT_ROOT" \
  python3 -c "
import json, os

def val(name):
    return os.environ.get(name) or None

target_repo = os.environ['CFG_TARGET_REPO']
bot_root = os.environ['BOT_ROOT']

existing = {}
try:
    with open(os.environ['CONFIG_FILE']) as _f:
        existing = json.load(_f)
except (OSError, ValueError):
    pass
existing_reviewer = existing.get('reviewer') or {}
existing_labels = existing.get('labels') or {
    'prLabels': [], 'issueLabels': [], 'disabledTestLabel': ''
}
existing_schedules = dict(existing.get('schedules') or {
    'syncRepo': False, 'syncRepoPath': None
})
if not existing_schedules.get('syncRepo') and 'syncRepo' not in existing_schedules:
    existing_schedules['syncRepo'] = False
# Only a named config carries an offset; the default's file stays as it was.
if os.environ.get('BOT_INSTANCE'):
    existing_schedules['minuteOffset'] = int(os.environ['CFG_MINUTE_OFFSET'])

# docsDir is stored relative to this directory, derived from the *resolved*
# checkout so it does not depend on which base the path was typed against.
if os.path.isabs(target_repo):
    _target_abs = os.path.normpath(target_repo)
else:
    _bot_base = os.path.normpath(os.path.join(bot_root, target_repo))
    _parent_base = os.path.normpath(os.path.join(os.path.dirname(bot_root), target_repo))
    if os.path.exists(os.path.join(_bot_base, '.git')):
        _target_abs = _bot_base
    elif os.path.exists(os.path.join(_parent_base, '.git')):
        _target_abs = _parent_base
    else:
        _target_abs = _bot_base
docs_dir = os.path.join(os.path.relpath(_target_abs, bot_root), 'docs')

config = {
    'project': {
        **(existing.get('project') or {}),
        'name': os.environ['CFG_PROJECT_NAME'],
        'org': os.environ['CFG_ORG'],
        'prRepository': os.environ['CFG_PR_REPO'],
        'issueRepository': os.environ['CFG_ISSUE_REPO'],
        'defaultBranch': os.environ['CFG_DEFAULT_BRANCH'],
        'targetRepoPath': target_repo,
        'profile': os.environ['CFG_PROFILE'],
    },
    # What the wizard does not ask about (claudeBin, and the model of the agent
    # not chosen, ...) is carried forward; a re-run to change one answer must not
    # reset the rest.
    'reviewer': {
        **{
            'claudeBin': None,
            'claudeModel': None,
            'bravebotModel': None,
            'claudeDetectModel': None,
            'claudeValidateModel': None,
            'bravebotDetectModel': None,
            'bravebotValidateModel': None,
        },
        **existing_reviewer,
        'username': os.environ['CFG_REVIEWER_USER'],
        'ghConfigDir': val('CFG_REVIEWER_DIR'),
        'agent': os.environ['CFG_REVIEW_AGENT'],
        'bravebotBin': val('CFG_BRAVEBOT_BIN'),
        os.environ['CFG_MODEL_KEY']: val('CFG_MODEL_VALUE'),
        os.environ['CFG_DETECT_KEY']: val('CFG_DETECT_VALUE'),
        os.environ['CFG_VALIDATE_KEY']: val('CFG_VALIDATE_VALUE'),
    },
    'labels': existing_labels,
    'bestPractices': {
        'docsDir': docs_dir,
        'indexFile': 'best_practices.md',
        'securityFile': 'SECURITY.md',
    },
    'schedules': existing_schedules,
}
with open(os.environ['CONFIG_FILE'], 'w') as f:
    json.dump(config, f, indent=2)
    f.write('\\n')
"
  echo ""
  echo "✓ Config written to $CONFIG_FILE"
  echo ""
fi

# Source config (needed for all subsequent steps)
source "$SCRIPT_DIR/lib/load-config.sh"

# ─── Step 2: .envrc ──────────────────────────────────────────────────────────
#
# Every cron line begins `cd $PROJECT_ROOT && source .envrc && ...`, so a
# missing .envrc returns 1 and silently cancels the whole job.
if [ -f "$PROJECT_ROOT/.envrc" ]; then
  echo "✓ .envrc already exists"
else
  cat > "$PROJECT_ROOT/.envrc" <<'ENVRC'
# Generated by scripts/setup.sh. Gitignored — safe to edit.
# Loads and validates config.json. Sourced by every cron job (a missing or failing
# .envrc cancels the job), and by direnv for interactive shells here. It sets no
# gh or git identity: scheduled jobs get the reviewer's through scripts/as-reviewer.sh.
_bot_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
_bot_dir="${_bot_dir:-$PWD}"
source "$_bot_dir/scripts/lib/load-config.sh"
unset _bot_dir
ENVRC
  echo "✓ .envrc created"
fi
echo ""

# ─── Step 3: Org members cache ───────────────────────────────────────────────

ORG_MEMBERS_FILE="$BOT_STATE_DIR/org-members.txt"
mkdir -p "$BOT_STATE_DIR"

# `gh api /orgs/<org>/members` lists only the public members unless the account
# asking belongs to the org, so a list fetched here can be far shorter than the
# real one -- and every author missing from it is skipped by the review jobs. A
# named config of the same org therefore starts from the default config's list.
DEFAULT_MEMBERS_FILE="$(bot_instance_state_dir "")/org-members.txt"
DEFAULT_ORG=$(jq -r '.project.org // empty' "$(bot_instance_config "")" 2>/dev/null || true)

if [ -f "$ORG_MEMBERS_FILE" ]; then
  echo "✓ Org members file found: $(wc -l < "$ORG_MEMBERS_FILE") members"
elif [ -n "$BOT_INSTANCE" ] && [ -s "$DEFAULT_MEMBERS_FILE" ] && [ "$DEFAULT_ORG" = "$BOT_ORG" ]; then
  cp "$DEFAULT_MEMBERS_FILE" "$ORG_MEMBERS_FILE"
  echo "✓ Copied the default config's org members: $(wc -l < "$ORG_MEMBERS_FILE") members of $BOT_ORG"
else
  echo "No org members cache found."
  if [ -t 0 ]; then
    read -p "  Generate it now via GitHub API? (Y/n) " -n 1 -r
    echo
  else
    REPLY=n
  fi
  if [[ ! $REPLY =~ ^[Nn]$ ]]; then
    echo "  Fetching members of $BOT_ORG..."
    if gh api "/orgs/$BOT_ORG/members" --paginate --jq '.[].login' > "$ORG_MEMBERS_FILE" 2>/dev/null; then
      echo "  ✓ Wrote $(wc -l < "$ORG_MEMBERS_FILE") members to $ORG_MEMBERS_FILE"
      echo "    (Only public members are listed unless the gh account in use belongs to $BOT_ORG;"
      echo "     a PR from anyone missing is skipped. Check the count.)"
    else
      echo "  ⚠️  Failed to fetch org members (check gh auth and org access)"
      echo "     Create it manually: one GitHub username per line"
      rm -f "$ORG_MEMBERS_FILE"
    fi
  else
    echo "  Skipped. Create it manually when ready:"
    echo "    gh api /orgs/$BOT_ORG/members --paginate --jq '.[].login' > $ORG_MEMBERS_FILE"
  fi
fi
echo ""

# ─── Step 4: Dev virtualenv ──────────────────────────────────────────────────

if [ -x "$PROJECT_ROOT/.venv/bin/python" ]; then
  echo "✓ .venv already exists"
elif "$SCRIPT_DIR/install-dev-deps.sh" >/dev/null 2>&1; then
  echo "✓ .venv created (make test / make lint)"
else
  echo "⚠️  Could not create .venv. Run scripts/install-dev-deps.sh to see why."
fi
echo ""

# ─── Step 4b: Agent links ────────────────────────────────────────────────────
#
# agents/ holds the skills and subagents. The sessions run
# `python3 .claude/skills/review-prs/select-candidates.py`, and each agent tool looks
# in its own directory, so those are symlinks (and Codex TOML files) made here.

if python3 "$PROJECT_ROOT/agents/setup.py" link; then
  echo "✓ agents/ linked into .claude/, .agents/, .bravebot/, .cursor/ and .codex/"
else
  echo "⚠️  Linking agents/ failed. Run 'make link-agents' to see why; scheduled reviews need .claude/skills."
fi
echo "  (bravebot asks once to vouch for .bravebot/skills; this script does not grant that.)"
echo ""

# ─── Step 5: Reviewer gh account ─────────────────────────────────────────────
# Scheduled /review-prs jobs run through scripts/as-reviewer.sh, which reads the
# login from the directory below. It is a gh config directory of its own, so the
# login never enters your gh config.

REVIEWER_LOGGED_IN=false
{
  reviewer_gh() {
    env -u GH_TOKEN -u GITHUB_TOKEN -u GH_ENTERPRISE_TOKEN -u GITHUB_ENTERPRISE_TOKEN \
      GH_CONFIG_DIR="$REVIEWER_GH_CONFIG_DIR" gh "$@"
  }
  reviewer_login() { reviewer_gh api user --jq .login 2>/dev/null || true; }
  same_login() {
    [ "$(tr '[:upper:]' '[:lower:]' <<< "$1")" = "$(tr '[:upper:]' '[:lower:]' <<< "$2")" ]
  }

  mkdir -p "$REVIEWER_GH_CONFIG_DIR"
  chmod 700 "$REVIEWER_GH_CONFIG_DIR"

  # `gh auth token` alone is not proof of a login here: gh falls back to the system
  # keyring, which every GH_CONFIG_DIR shares, so an empty directory can hand back
  # another reviewer's token. `gh auth status` only reports what this directory holds.
  REVIEWER_LOGIN=""
  if reviewer_gh auth status --hostname github.com >/dev/null 2>&1 \
     && reviewer_gh auth token --hostname github.com >/dev/null 2>&1; then
    REVIEWER_LOGIN=$(reviewer_login)
  fi

  if [ -z "$REVIEWER_LOGIN" ]; then
    echo "Reviewer account: $REVIEWER_USERNAME has no gh login yet."
    echo ""
    echo "  The login is stored in $REVIEWER_GH_CONFIG_DIR"
    echo "  (GH_CONFIG_DIR points gh there; your own gh config is not touched)."
    echo "  --insecure-storage keeps the token in that directory's hosts.yml (mode 600). Without"
    echo "  it gh uses the system keyring, which every GH_CONFIG_DIR shares: logging a second"
    echo "  reviewer in would replace the first one's token."
    echo ""
    echo "  1. Open https://github.com in a browser signed in as $REVIEWER_USERNAME."
    echo "     If you are signed in as someone else, use a private window."
    echo "  2. Run:"
    echo "       GH_CONFIG_DIR=$REVIEWER_GH_CONFIG_DIR gh auth login --hostname github.com --web --skip-ssh-key --insecure-storage"
    echo "  3. gh prints a one-time code and opens github.com/login/device."
    echo "     Enter the code as $REVIEWER_USERNAME and authorize."
    echo ""
    echo "  To use a personal access token instead (classic, 'repo' scope):"
    echo "       GH_CONFIG_DIR=$REVIEWER_GH_CONFIG_DIR gh auth login --hostname github.com --with-token --insecure-storage"
    echo ""
    if [ -t 0 ]; then
      read -p "  Run step 2 now? (Y/n) " -n 1 -r
      echo
      if [[ ! $REPLY =~ ^[Nn]$ ]]; then
        reviewer_gh auth login --hostname github.com --web --skip-ssh-key --insecure-storage || true
        REVIEWER_LOGIN=$(reviewer_login)
      fi
    fi
  fi

  if [ -z "$REVIEWER_LOGIN" ]; then
    echo "⚠️  Reviewer '$REVIEWER_USERNAME' is not logged in. Scheduled reviews will"
    echo "   fail until it is (there is no other account to fall back to). Run the command above,"
    echo "   or re-run 'make setup'."
  elif ! same_login "$REVIEWER_LOGIN" "$REVIEWER_USERNAME"; then
    echo "⚠️  $REVIEWER_GH_CONFIG_DIR is logged in as '$REVIEWER_LOGIN', not"
    echo "   '$REVIEWER_USERNAME'. Scheduled reviews refuse to run as the wrong account."
    echo "   Log that one out, then sign in again as $REVIEWER_USERNAME:"
    echo "     GH_CONFIG_DIR=$REVIEWER_GH_CONFIG_DIR gh auth logout --hostname github.com"
    echo "     GH_CONFIG_DIR=$REVIEWER_GH_CONFIG_DIR gh auth login --hostname github.com --web --skip-ssh-key --insecure-storage"
  else
    REVIEWER_LOGGED_IN=true
    echo "✓ Reviewer '$REVIEWER_LOGIN' is logged in ($REVIEWER_GH_CONFIG_DIR)"
    echo "  Scheduled /review-prs jobs and the review-request poll run as this account."
    REVIEWER_PERMS=$(reviewer_gh api "repos/$BOT_PR_REPO" --jq '.permissions | if .admin or .maintain or .push then "write" elif .triage then "triage" elif .pull then "read" else "none" end' 2>/dev/null || echo "")
    case "$REVIEWER_PERMS" in
      write) echo "  ✓ Has write access to $BOT_PR_REPO: its approvals count." ;;
      triage|read)
        echo "  ⚠️  Has only $REVIEWER_PERMS access to $BOT_PR_REPO. Its reviews post, but an"
        echo "     approval from an account without write access does not satisfy required reviews."
        ;;
      none) echo "  ⚠️  Cannot see $BOT_PR_REPO. Invite $REVIEWER_USERNAME as a collaborator." ;;
      *) echo "  ℹ️  Could not read $REVIEWER_USERNAME's access to $BOT_PR_REPO." ;;
    esac
  fi
}
echo ""

# ─── Step 6: Schedules ───────────────────────────────────────────────────────
#
# The crontab lines are built from config.json when they are installed -- which
# agent the sessions start, and the PATH that agent's binary needs -- so an
# installed block goes stale when the agent above changes. Nothing is installed
# without an answer, and the default is whatever is installed now.

SCHEDULES_INSTALLED=false
source "$SCRIPT_DIR/lib/cron-blocks.sh"
SCHEDULE_LABEL=$(bot_instance_label "$BOT_PROJECT_NAME" "$BOT_INSTANCE")
CRON_NOW=$(crontab -l 2>/dev/null || true)
DEFAULT_SCHEDULES=n
for name in "${BOT_CRON_MARKER_NAMES[@]}"; do
  if grep -qxF "# === $name ($SCHEDULE_LABEL:review) scheduled jobs ===" <<< "$CRON_NOW"; then
    DEFAULT_SCHEDULES=y
  fi
done

echo "─── Schedules ───"
if ! command -v crontab >/dev/null 2>&1; then
  echo "ℹ️  crontab is not available on this machine — skipping schedules."
elif [ ! -t 0 ]; then
  echo "ℹ️  No terminal — skipping. Run 'make schedules' to install them."
else
  echo "Review cron jobs for profile '$BOT_PROFILE', built from the agent chosen above."
  [ "$DEFAULT_SCHEDULES" = n ] || echo "Currently installed for $SCHEDULE_LABEL — reinstalling picks up a changed agent."
  read -p "Install the review schedules? (y/n) [$DEFAULT_SCHEDULES]: " SCHEDULE_CHOICE
  SCHEDULE_CHOICE="$(tr '[:upper:]' '[:lower:]' <<< "${SCHEDULE_CHOICE:-$DEFAULT_SCHEDULES}")"
  case "$SCHEDULE_CHOICE" in
    y|yes)
      if "$SCRIPT_DIR/sync-schedules.sh" --instance "${BOT_INSTANCE:-default}"; then
        SCHEDULES_INSTALLED=true
      else
        echo "⚠️  Installing the schedules failed (see above). Fix it, then run 'make schedules'."
      fi ;;
    *) echo "  Left the crontab alone." ;;
  esac
fi
echo ""

# ─── Done ─────────────────────────────────────────────────────────────────────

echo "==================================="
echo "  Setup Complete!"
echo "==================================="
echo ""
echo "  Config:    $CONFIG_NAME${BOT_INSTANCE:+ (instance $BOT_INSTANCE, worktrees only)}"
echo "  Project:   $BOT_PROJECT_NAME"
echo "  PR repo:   $BOT_PR_REPO"
echo "  Checkout:  $BOT_TARGET_REPO_DIR"
echo ""

NEXT=()
if [ ! -d "$BOT_TARGET_REPO_DIR/.git" ] && [ ! -f "$BOT_TARGET_REPO_DIR/.git" ]; then
  NEXT+=("Clone $BOT_PR_REPO to $BOT_TARGET_REPO_DIR (or fix project.targetRepoPath in config.json)")
fi
if [ "$REVIEWER_LOGGED_IN" != true ]; then
  NEXT+=("Log in the reviewer: GH_CONFIG_DIR=$REVIEWER_GH_CONFIG_DIR gh auth login --hostname github.com --web --skip-ssh-key --insecure-storage")
fi
if [ "$SCHEDULES_INSTALLED" != true ]; then
  NEXT+=("Run 'make schedules INSTANCE=${BOT_INSTANCE:-default}' to install the cron jobs (or re-run 'make setup'); a changed agent needs it again")
fi

if [ ${#NEXT[@]} -gt 0 ]; then
  echo "Next steps:"
  for i in "${!NEXT[@]}"; do
    echo "  $((i+1)). ${NEXT[$i]}"
  done
  echo ""
fi

echo "Review once by hand: ./scripts/review-session.sh -- 1d open --auto"
echo "Try the checks:      make check"
echo ""
