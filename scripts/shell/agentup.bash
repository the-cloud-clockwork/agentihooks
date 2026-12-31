# shellcheck shell=bash
# agentup starts Claude Code on a stored claude ai login, or Codex with --codex. The installer writes this text into
# the managed shell block, so it must read the same in bash and zsh.
agentup() {
  local arg codex='' slotted='' slot=1
  local words=()
  for arg in "$@"; do
    case $arg in
      --) break ;;
      --codex) codex=1 ;;
      --help)
        printf '%s\n' \
          'agentup [--slot N] [claude flags]          start Claude Code on claude ai login slot N, 1 without --slot' \
          'agentup --codex [--slot N] [codex args]    start Codex on Codex account N, else the account the router picks' \
          '' \
          '-r and --resume resume a conversation in both. agentihooks codex slots lists the Codex accounts.' \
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
        slotted=1 slot=${2-}
        if (($# > 1)); then shift; fi
        ;;
      --slot=*) slotted=1 slot=${1#--slot=} ;;
      -r | --resume) if [[ -n $codex ]]; then words+=(resume); else words+=("$1"); fi ;;
      --resume=*) if [[ -n $codex ]]; then words+=(resume "${1#--resume=}"); else words+=("$1"); fi ;;
      *) words+=("$1") ;;
    esac
    shift
  done
  if [[ -z $codex ]]; then
    agentihooks claude --route claude-ai --slot "$slot" "${words[@]}"
  elif [[ -n $slotted ]]; then
    agentihooks codex --slot "$slot" "${words[@]}"
  else
    agentihooks codex "${words[@]}"
  fi
}
