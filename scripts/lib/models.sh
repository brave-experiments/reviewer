#!/bin/bash
# Model names: what one may look like, and the picker `make setup` asks with.
#
#   bot_model_name_ok <name>             status 0 when the name is usable
#   bot_pick_model <var> <agent> [current] [role]
#                                        show the choices for the agent, read one
#                                        and put the model in $var ('' means "the
#                                        agent's own choice"). role is session (the
#                                        default), detect or validate: the model of
#                                        one of the two review passes, where ''
#                                        means the model its agent file names
#                                        (sonnet for detect, opus for validate)
#
# A model is chosen per config (reviewer.claudeModel for the claude agent,
# reviewer.bravebotModel for bravebot), so two reviewer accounts in one checkout
# can run on different models. See docs/review-agents.md.
#
# The Claude model reaches a crontab line unquoted (`review-session.sh --model X`),
# so a name is held to the characters real model names use: nothing a shell reads
# as syntax, no whitespace. Written to work in bash 3.2, which is macOS's.

bot_model_name_ok() {
  local re='^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$'
  [[ "${1:-}" =~ $re ]]
}

# Models the OPENAI_API_KEY in the environment can use, one per line, or nothing
# when there is no key, no curl or no answer. The listing says nothing about what
# a model can do, so the ids of embedding, speech, image and search models are
# filtered out by name; that is a heuristic, and the picker also takes a typed id.
# The key goes to curl through stdin so it is not in any process listing.
bot_list_openai_models() {
  [ -n "${OPENAI_API_KEY:-}" ] || return 0
  command -v curl >/dev/null 2>&1 || return 0
  printf 'header = "Authorization: Bearer %s"\n' "$OPENAI_API_KEY" \
    | curl -fsS --max-time 10 --config - https://api.openai.com/v1/models 2>/dev/null \
    | jq -r '.data[].id' 2>/dev/null \
    | grep -E '^(gpt|o[0-9]|chatgpt)' \
    | grep -Ev '(embedding|audio|realtime|tts|whisper|image|transcribe|moderation|search|dall|codex-mini|instruct)' \
    | sort -u \
    || true
}

# A model id after a fixed prefix (`openai/` or `chatgpt/`). A number picks from the
# list the key gave, anything else is taken as the id. Puts prefix+id in $var.
bot_ask_prefixed_model() {
  local var="$1" prefix="$2" current="${3:-}"
  local ids=() id answer default="" full="" i=0
  [[ "$current" == "$prefix"* ]] && default="${current#"$prefix"}"

  if [ "$prefix" = "openai/" ]; then
    while IFS= read -r id; do
      [ -n "$id" ] && ids+=("$id")
    done < <(bot_list_openai_models)
    if [ "${#ids[@]}" -gt 0 ]; then
      echo "  Models your OPENAI_API_KEY lists (embedding, speech and image models left out):"
      for id in "${ids[@]}"; do
        i=$((i + 1))
        echo "    $i) $id"
      done
    elif [ -z "${OPENAI_API_KEY:-}" ]; then
      echo "  Set OPENAI_API_KEY and run this again to list the models your key can use;"
      echo "  until then, type the model id."
    else
      echo "  OpenAI did not list any models for that key; type the model id."
    fi
  fi

  while true; do
    if [ -n "$default" ]; then
      read -p "  Model id [$default]: " answer || return 1
      answer="${answer:-$default}"
    else
      read -p "  Model id: " answer || return 1
    fi
    if [[ "$answer" =~ ^[0-9]+$ ]] && [ "${#ids[@]}" -gt 0 ] \
        && [ "$answer" -ge 1 ] && [ "$answer" -le "${#ids[@]}" ]; then
      answer="${ids[$((answer - 1))]}"
    fi
    answer="${answer#"$prefix"}"
    full="$prefix$answer"
    if [ -n "$answer" ] && bot_model_name_ok "$full"; then
      break
    fi
    echo "  ⚠️  Use letters, digits and . _ : / @ + - only."
  done
  printf -v "$var" '%s' "$full"
}

# A whole model name, typed.
bot_ask_model_name() {
  local var="$1" default="${2:-}" answer=""
  while true; do
    read -p "  Model name${default:+ [$default]}: " answer || return 1
    answer="${answer:-$default}"
    if bot_model_name_ok "$answer"; then
      break
    fi
    echo "  ⚠️  Use letters, digits and . _ : / @ + - only."
  done
  printf -v "$var" '%s' "$answer"
}

bot_pick_model() {
  local var="$1" agent="$2" current="${3:-}" role="${4:-session}"
  local labels=() values=() kinds=() builtin=""
  local i n default=1 choice chosen="" known=false

  case "$role" in
    session) ;;
    detect) builtin=sonnet ;;
    validate) builtin=opus ;;
    *)
      echo "Error: no model choices for role '$role'." >&2
      return 1
      ;;
  esac

  case "$agent" in
    claude)
      if [ -z "$builtin" ]; then
        labels=("sonnet (the default: a session only runs scripts and launches subagents)"
                "opus" "haiku" "Another model name")
        values=(sonnet opus haiku "")
        kinds=(fixed fixed fixed free)
      else
        labels=("$builtin (the $role pass's own model)"
                "sonnet" "opus" "haiku" "Another model name")
        values=("" sonnet opus haiku "")
        kinds=(fixed fixed fixed fixed free)
      fi
      ;;
    bravebot)
      labels=("bravebot's own model (none named here: its settings and sign-in decide)"
              "OpenAI, through an API key (openai/<model id>)"
              "ChatGPT sign-in (chatgpt/<model id>)"
              "Another service (<service>/<model id>)")
      [ -n "$builtin" ] \
        && labels[0]="the $role pass's own model ($builtin, as bravebot resolves that tier)"
      values=("" "openai/" "chatgpt/" "")
      kinds=(fixed prefix prefix free)
      ;;
    *)
      echo "Error: no model choices for agent '$agent'." >&2
      return 1
      ;;
  esac
  n=${#labels[@]}

  # What is set now is the default, and is offered as such when it is not on the list.
  if [ -n "$current" ]; then
    for ((i = 0; i < n; i++)); do
      if [ "${kinds[$i]}" = fixed ] && [ "${values[$i]}" = "$current" ]; then
        default=$((i + 1))
        known=true
      fi
    done
    if ! $known; then
      labels=("Keep $current" "${labels[@]}")
      values=("$current" "${values[@]}")
      kinds=(fixed "${kinds[@]}")
      n=$((n + 1))
      default=1
    fi
  fi

  if [ -z "$builtin" ]; then
    echo "Models for the $agent agent:"
  else
    echo "Models for the $role pass of the $agent agent:"
  fi
  for ((i = 0; i < n; i++)); do
    echo "  $((i + 1))) ${labels[$i]}"
  done
  while true; do
    read -p "Model [$default]: " choice || choice=""
    choice="${choice:-$default}"
    if [[ "$choice" =~ ^[0-9]+$ ]] && [ "$choice" -ge 1 ] && [ "$choice" -le "$n" ]; then
      break
    fi
    echo "  ⚠️  Enter a number from 1 to $n."
  done

  i=$((choice - 1))
  case "${kinds[$i]}" in
    fixed) chosen="${values[$i]}" ;;
    prefix) bot_ask_prefixed_model chosen "${values[$i]}" "$current" || return 1 ;;
    free) bot_ask_model_name chosen "$current" || return 1 ;;
  esac

  case "$chosen" in
    openai/*)
      echo "  bravebot reads the key from its own store when cron runs it, not from your shell:"
      echo "    bravebot auth login gateway openai"
      ;;
    chatgpt/*)
      echo "  Sign in once with: bravebot auth login   (and pick the ChatGPT way)"
      ;;
  esac
  printf -v "$var" '%s' "$chosen"
}
