#!/usr/bin/env bash
set -euo pipefail
root="${CI_BOX_ROOT:-}"
mounts="${CI_BOX_MOUNTS:-/proc/self/mountinfo}"
agent="$root/var/lib/rancher/k3s/agent"
state="$root/var/lib/ci-box"
run="$root/run/ci-box"
mapfile -t throwaway < <(grep -E '^(/[A-Za-z0-9][A-Za-z0-9._-]*){3,}$' "$root/usr/local/etc/ci-box-throwaway")
(( ${#throwaway[@]} )) || { echo "the list of folders to drop is empty or missing" >&2; exit 1; }

forget_clean() {
  rm -f "$state/clean"
  sync "$state"
}

holds_mount() {
  awk -v at="$(readlink -f "$1")" '
    $5 == at || index($5, at "/") == 1 { found = 1 }
    END { exit !found }' "$mounts" || return 1
  echo "$1 holds a mount point, left alone" >&2
}

set_aside() {
  local stamp dir
  stamp="$(date +%s)"
  for dir in "${throwaway[@]}"; do
    [[ -d "$root$dir" ]] || continue
    holds_mount "$root$dir" || mv "$root$dir" "$root$dir.old-$stamp"
  done
  if [[ -f "$agent/containerd.old-$stamp/containerd.log" ]]; then
    mv "$agent/containerd.old-$stamp/containerd.log" "$state/containerd-before-$stamp.log"
  fi
  find "$state" -name 'containerd-before-*.log' -mtime +7 -delete
}

case "${1:-}" in
  start)
    mkdir -p "$state" "$run"
    if [[ -e "$root/run/k3s/containerd" ]]; then
      forget_clean
      echo "k3s already ran since this boot, nothing set aside"
      exit 0
    fi
    dropin="$agent/etc/containerd/config-v3.toml.d/50-volatile.toml"
    [[ ! -f "$dropin" ]] || sha256sum < "$dropin" > "$run/containerd.sha256"
    if [[ -e "$state/clean" ]]; then
      forget_clean
      echo "clean shutdown, images kept"
    else
      set_aside
      echo "unclean shutdown, CI state set aside"
    fi
    systemctl start --no-block ci-box-sweep.service
    ;;
  sweep)
    for dir in "${throwaway[@]}"; do
      for old in "$root$dir".old-*; do
        [[ -d "$old" ]] || continue
        holds_mount "$old" || find "$old" -xdev -delete
      done
    done
    ;;
  stop)
    [[ "$(systemctl is-system-running)" == stopping ]] || exit 0
    sync
    : > "$state/clean"
    sync "$state/clean" "$state"
    ;;
  *)
    echo "usage: ci-box-boot start|sweep|stop" >&2
    exit 2
    ;;
esac
