# shellcheck shell=bash
# agentup starts Claude Code on a stored claude ai login, or Codex on a stored Codex login with --codex. The installer
# writes this text into the managed shell block, so it must read the same in bash and zsh.
agentup() {
  local arg codex='' slot=1
  local words=()
  for arg in "$@"; do
    case $arg in
      --) break ;;
      --codex) codex=1 ;;
      --help)
        printf '%s\n' \
          'agentup [--slot N] [claude flags]          start Claude Code on claude ai login slot N' \
          'agentup --codex [--slot N] [codex args]    start Codex on Codex login slot N' \
          '' \
          'Slot 1 without --slot. -r and --resume resume a conversation in both.' \
          'The slots: agentihooks claude login --master --list, agentihooks codex login --list.' \
          'The flags of each: claude --help, codex --help.'
        return 0
        ;;
    esac
  done
  while (($#)); do
    case $1 in
      --)
        words+=("$@")
        break
        ;;
      --codex) ;;
      --slot)
        slot=${2-}
        if (($# > 1)); then shift; fi
        ;;
      --slot=*) slot=${1#--slot=} ;;
      -r | --resume) if [[ -n $codex ]]; then words+=(resume); else words+=("$1"); fi ;;
      --resume=*) if [[ -n $codex ]]; then words+=(resume "${1#--resume=}"); else words+=("$1"); fi ;;
      *) words+=("$1") ;;
    esac
    shift
  done
  if [[ -n $codex ]]; then
    agentihooks codex --slot "$slot" "${words[@]}"
  else
    agentihooks claude --route claude-ai --slot "$slot" "${words[@]}"
  fi
}
