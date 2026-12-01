#!/bin/bash
# Instances: several configs (and so several reviewer accounts) from one checkout.
#
# The default instance is config.json with its state in .ignore/, exactly as it
# was before instances existed. A named instance is config.<name>.json with its
# state in .ignore/instances/<name>/, picked by $BOT_INSTANCE. Mirrors the
# instance helpers in lib/load_config.py -- keep the two in sync.
#
# Needs BOT_DIR. Provides:
#   bot_instance_error <name>    prints why the name is unusable; status 1 if so
#   bot_instance_config <name>   path of the config file ('' is config.json)
#   bot_instance_state_dir <name>  path of the state directory
#   bot_instances                one name per line; the default config.json is
#                                listed as `default` (a reserved word, so it
#                                cannot be a named instance), then each
#                                config.<name>.json
#   bot_for_each_instance <script> [args...]
#                                run <script> once per configured instance with
#                                BOT_INSTANCE set; status 1 if none is configured
#   bot_instance_label <project> <name>   `project` or `project@name`, the part of a
#                                cron marker that tells instances apart

BOT_RESERVED_INSTANCES=" default example test "

bot_instance_error() {
  local name="$1"
  if [[ ! "$name" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    printf "'%s' is not a valid instance name: use lowercase letters, digits, '-' and '_', starting with a letter or digit\n" "$name"
    return 1
  fi
  case "$BOT_RESERVED_INSTANCES" in
    *" $name "*) printf "'%s' is reserved and cannot name an instance\n" "$name"; return 1 ;;
  esac
  return 0
}

bot_instance_config() {
  if [ -n "$1" ]; then
    printf '%s\n' "$BOT_DIR/config.$1.json"
  else
    printf '%s\n' "$BOT_DIR/config.json"
  fi
}

bot_instance_state_dir() {
  if [ -n "$1" ]; then
    printf '%s\n' "$BOT_DIR/.ignore/instances/$1"
  else
    printf '%s\n' "$BOT_DIR/.ignore"
  fi
}

# Every configured instance, the default first. The default is listed when
# config.json exists; a checkout with only named configs has none.
bot_instances() {
  local f name
  [ -f "$BOT_DIR/config.json" ] && echo "default"
  for f in "$BOT_DIR"/config.*.json; do
    [ -f "$f" ] || continue
    name="${f##*/config.}"
    name="${name%.json}"
    # config.example.json is the template, not an instance.
    bot_instance_error "$name" >/dev/null || continue
    echo "$name"
  done
}

# Run a script once per configured instance, each as its own BOT_INSTANCE, and
# fail if any run failed. Returns 1 without running anything when no config
# exists, so the caller can fall through to its single-config path.
bot_for_each_instance() {
  local script="$1" name rc=0 ran=false
  shift
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    ran=true
    [ "$name" = default ] && name=""
    BOT_INSTANCE="$name" "$script" "$@" || rc=$?
  done < <(bot_instances)
  $ran || return 1
  return $rc
}

bot_instance_label() {
  printf '%s%s\n' "$1" "${2:+@$2}"
}
