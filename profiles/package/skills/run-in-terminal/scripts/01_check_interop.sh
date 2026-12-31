#!/usr/bin/env bash
set -euo pipefail

if command -v herdr >/dev/null 2>&1; then
  exit 0
fi
for terminal in xdg-terminal-exec x-terminal-emulator gnome-terminal konsole xfce4-terminal kitty wezterm alacritty; do
  if command -v "$terminal" >/dev/null 2>&1; then
    exit 0
  fi
done
if [[ "$(uname -s)" == "Darwin" ]] && command -v osascript >/dev/null 2>&1; then
  exit 0
fi
echo 'Install herdr or a Linux terminal, then run the command again.' >&2
exit 1
