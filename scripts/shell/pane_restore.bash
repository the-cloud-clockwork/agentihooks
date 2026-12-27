# shellcheck shell=bash
# Pane restore, sourced by the managed shell block in an interactive bash of a herdr pane. Unless
# AGENTIHOOKS_PANE_RESTORE says off, the first shell of the pane keeps its last typed command in a journal and asks
# `agentihooks pane restore --auto` on its first prompt to run it again when it started an agent or was still running.

__ahp_histcontrol() {
  local IFS=: part kept=() changed=0
  for part in ${HISTCONTROL-}; do
    case $part in
      ignoreboth) kept+=(ignorespace) changed=1 ;;
      ignoredups) changed=1 ;;
      *) kept+=("$part") ;;
    esac
  done
  if ((changed)); then
    __ahp_dedupe=1
    HISTCONTROL="${kept[*]}"
  fi
}

__ahp_escape() {
  local LC_ALL=C text=$1
  text=${text//\\/\\\\}
  text=${text//\"/\\\"}
  text=${text//$'\n'/\\n}
  text=${text//$'\r'/\\r}
  text=${text//$'\t'/\\t}
  REPLY=${text//[$'\001'-$'\037'$'\177']/}
}

__ahp_alias() {
  local word name='^[A-Za-z_][A-Za-z0-9_]*='
  REPLY=
  set -f
  for word in $1; do
    [[ $word =~ $name ]] && continue
    REPLY=${BASH_ALIASES[$word]-}
    return 0
  done
}

__ahp_pre() {
  local last number text kind=typed dup=false command cwd alias='' old=()
  local shape='^[[:space:]]*([0-9]+)[* ] (.*)$'
  last=$(HISTTIMEFORMAT='' builtin history 1)
  [[ $last =~ $shape ]] || return 0
  number=${BASH_REMATCH[1]} text=${BASH_REMATCH[2]}
  if ((number < __ahp_histcmd)) && [[ -z $__ahp_seen || $(HISTTIMEFORMAT='%s ' builtin history 1) == "$__ahp_seen" ]]; then
    kind=private text=
  else
    case $text in
      'agentihooks pane' | 'agentihooks pane '* | exit | 'exit '* | logout) return 0 ;;
      *agentihooks-claude-terminal/*) kind=managed text= ;;
    esac
  fi
  __ahp_escape "$text"
  command=$REPLY
  __ahp_escape "$PWD"
  cwd=$REPLY
  __ahp_alias "$text"
  if [[ -n $REPLY ]]; then
    __ahp_escape "$REPLY"
    alias=",\"alias\":\"$REPLY\""
  fi
  if [[ $kind == typed && $__ahp_dedupe == 1 && $command == "$__ahp_prev_cmd" ]] && ((number == __ahp_prev_hist + 1)); then
    dup=true
  fi
  umask 077
  if [[ -r $__ahp_run ]]; then
    mapfile -t old < "$__ahp_run"
    if [[ ${old[*]} == *'"event":"agent"'* ]]; then
      printf '%s\n' "${old[@]}" > "${__ahp_run%.run}.agent"
    fi
  fi
  printf '{"event":"start","at":%s,"shell":"%s","hist":%s,"dup":%s,"kind":"%s"%s,"cwd":"%s","command":"%s"}\n' \
    "$EPOCHSECONDS" "$__ahp_life" "$number" "$dup" "$kind" "$alias" "$cwd" "$command" > "$__ahp_run"
} 2> /dev/null

__ahp_load() {
  __ahp_lines=()
  [[ -r $__ahp_run ]] && mapfile -t __ahp_lines < "$__ahp_run"
  __ahp_head=${__ahp_lines[0]-}
  __ahp_tail=${__ahp_lines[-1]-}
} 2> /dev/null

__ahp_close() {
  [[ -n $__ahp_head && $__ahp_tail != '{"event":"end"'* ]] || return 1
  printf '{"event":"end","at":%s,"status":%s}\n' "$EPOCHSECONDS" "$1" >> "$__ahp_run"
} 2> /dev/null

__ahp_due() {
  [[ -n $__ahp_head ]] || return 1
  [[ $__ahp_tail != '{"event":"end"'* || "${__ahp_lines[*]}" == *'{"event":"'@(agent|launch)'"'* ]]
}

__ahp_typed_ahead() {
  read -r -t 0 && return 0
  sleep 0.15
  read -r -t 0
}

__ahp_history() {
  local entry='"hist":([0-9]+),"dup":(true|false),"kind":"typed",.*"command":"(.*)"\}$'
  [[ $__ahp_head =~ $entry ]] || return 0
  if [[ ${BASH_REMATCH[2]} == true ]]; then
    ((HISTCMD == BASH_REMATCH[1] + 1)) && builtin history -d "${BASH_REMATCH[1]}"
  else
    __ahp_prev_hist=${BASH_REMATCH[1]} __ahp_prev_cmd=${BASH_REMATCH[3]}
  fi
} 2> /dev/null

__ahp_prompt() {
  local status=$? mine="\"shell\":\"$__ahp_life\""
  __ahp_load
  if [[ -n $__ahp_first ]]; then
    __ahp_first=
    if [[ $__ahp_head != *"$mine"* ]] && __ahp_due && command -v agentihooks > /dev/null; then
      if ! __ahp_typed_ahead; then
        AGENTIHOOKS_PANE_AGE=$__ahp_age command agentihooks pane restore --auto
        status=$?
        __ahp_load
      fi
    fi
    __ahp_drop_session
  fi
  if [[ $__ahp_head == *"$mine"* ]] && __ahp_close "$status"; then
    __ahp_history
  fi
  case ":${HISTCONTROL-}:" in *:ignoreboth:* | *:ignoredups:*) __ahp_histcontrol ;; esac
  __ahp_histcmd=$HISTCMD __ahp_seen=''
  case ":${HISTCONTROL-}:" in *:erasedups:*) __ahp_seen=$(HISTTIMEFORMAT='%s ' builtin history 1) ;; esac
  return "$status"
}

__ahp_hook() {
  [[ ${PS0-} == *'$(__ahp_pre)'* ]] || PS0="${PS0-}"'$(__ahp_pre)'
  if [[ ${PROMPT_COMMAND@a} == *a* ]]; then
    [[ " ${PROMPT_COMMAND[*]} " == *' __ahp_prompt '* ]] || PROMPT_COMMAND=(__ahp_prompt "${PROMPT_COMMAND[@]}")
  elif [[ ${PROMPT_COMMAND-} != *__ahp_prompt* ]]; then
    PROMPT_COMMAND="__ahp_prompt${PROMPT_COMMAND:+;$PROMPT_COMMAND}"
  fi
}

__ahp_drop_session() {
  [[ ! -e $__ahp_kept ]] || command rm -- "$__ahp_kept"
} 2> /dev/null

# herdr writes a new pane to its session file seconds after it made it, and writes the file again soon after a restart.
# Only the file as it is while the pane shell starts tells a pane that came back from a new one at the same address.
__ahp_keep_session() {
  __ahp_age=$SECONDS __ahp_kept=${__ahp_run%.run}.saved
  __ahp_drop_session
  [[ ! -s $__ahp_run ]] || command cp -p -- "${HERDR_SOCKET_PATH%/*}/session.json" "$__ahp_kept"
} 2> /dev/null

__ahp_install() {
  [[ $- == *i* ]] || return 0
  ((BASH_VERSINFO[0] >= 5)) || return 0
  local switch=${AGENTIHOOKS_PANE_RESTORE-}
  switch=${switch//[[:space:]]/}
  case ${switch,,} in false | 0 | no | off) return 0 ;; esac
  [[ ${HERDR_ENV-} == 1 && -n ${HERDR_PANE_ID-} && -n ${HERDR_SOCKET_PATH-} ]] || return 0
  local pane="$HERDR_SOCKET_PATH|$HERDR_PANE_ID" folder="${AGENTIHOOKS_HOME:-$HOME/.agentihooks}/herdr/pane-commands"
  local successor=''
  if [[ ${AGENTIHOOKS_PANE_SHELL-} == "$pane|"* ]]; then
    if [[ -n ${__ahp_life-} ]]; then
      __ahp_hook
      return 0
    fi
    [[ ${AGENTIHOOKS_PANE_SHELL##*|} == "$$."* ]] || return 0
    successor=1
  fi
  [[ -d $folder ]] || mkdir -p -m 700 "$folder" 2> /dev/null || return 0
  __ahp_life="$$.${EPOCHREALTIME/[.,]/}"
  __ahp_run="$folder/${pane//[^A-Za-z0-9]/_}.run"
  __ahp_keep_session
  __ahp_first=1 __ahp_histcmd=0 __ahp_prev_hist=-1 __ahp_prev_cmd='' __ahp_dedupe=0 __ahp_seen=''
  export AGENTIHOOKS_PANE_SHELL="$pane|$__ahp_life"
  if [[ -n $successor ]]; then
    __ahp_first=
    __ahp_load
    __ahp_close 0
  fi
  __ahp_histcontrol
  __ahp_hook
}

__ahp_install
