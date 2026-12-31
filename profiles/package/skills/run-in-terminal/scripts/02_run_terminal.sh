#!/usr/bin/env bash
set -euo pipefail

DIR="${1:-$HOME}"
TITLE="${2:-$(basename "$DIR")}"
CMD="${3:-}"
if [[ ! -d "$DIR" ]]; then
  echo "ERROR: directory does not exist: $DIR" >&2
  exit 1
fi
DIR="$(cd "$DIR" && pwd)"
printf -v quoted_dir '%q' "$DIR"
INNER_BASH="cd $quoted_dir && ${CMD:-exec bash}"

if [[ "$(uname -s)" == "Darwin" ]]; then
  escaped="${INNER_BASH//\\/\\\\}"
  escaped="${escaped//\"/\\\"}"
  osascript -e "tell application \"Terminal\" to do script \"$escaped\"" >/dev/null
  exit 0
fi

if [[ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then
  echo 'A Linux terminal needs DISPLAY or WAYLAND_DISPLAY; use herdr on a headless host.' >&2
  exit 1
fi
if command -v xdg-terminal-exec >/dev/null 2>&1; then
  exec xdg-terminal-exec "--title=$TITLE" "--dir=$DIR" -- bash -c "$INNER_BASH"
elif command -v x-terminal-emulator >/dev/null 2>&1; then
  exec x-terminal-emulator -T "$TITLE" -e bash -c "$INNER_BASH"
elif command -v gnome-terminal >/dev/null 2>&1; then
  exec gnome-terminal --title "$TITLE" -- bash -c "$INNER_BASH"
elif command -v konsole >/dev/null 2>&1; then
  exec konsole --new-tab -p "tabtitle=$TITLE" -e bash -c "$INNER_BASH"
elif command -v xfce4-terminal >/dev/null 2>&1; then
  printf -v terminal_command '%q ' bash -c "$INNER_BASH"
  exec xfce4-terminal "--title=$TITLE" "--command=$terminal_command"
elif command -v kitty >/dev/null 2>&1; then
  exec kitty --title "$TITLE" --directory "$DIR" bash -c "$INNER_BASH"
elif command -v wezterm >/dev/null 2>&1; then
  exec wezterm start --cwd "$DIR" -- bash -c "$INNER_BASH"
elif command -v alacritty >/dev/null 2>&1; then
  exec alacritty --title "$TITLE" --working-directory "$DIR" -e bash -c "$INNER_BASH"
fi
echo 'Install herdr or a Linux terminal, then run the command again.' >&2
exit 1
