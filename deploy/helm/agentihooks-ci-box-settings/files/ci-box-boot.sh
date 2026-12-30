#!/usr/bin/env bash
set -euo pipefail
root="${CI_BOX_ROOT:-}"
mounts="${CI_BOX_MOUNTS:-/proc/self/mountinfo}"
agent="$root/var/lib/rancher/k3s/agent"
state="$root/var/lib/ci-box"
run="$root/run/ci-box"
pods="$root/var/lib/kubelet/pods"
pod_disk="$state/pods.img"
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

make_pod_disk() {
  local size="$1" loop
  umask 077
  truncate -s "$size" "$pod_disk"
  fallocate -l "$size" "$pod_disk"
  mke2fs -q -F -t ext4 -m 0 -b 4096 -g 4096 -i 32768 -O ^has_journal \
    -E lazy_itable_init=1,nodiscard "$pod_disk"
  loop="$(losetup --find --show --direct-io=on --sector-size 4096 "$pod_disk")"
  [[ "$(< "$root/sys/block/${loop##*/}/loop/dio")" == 1 ]] \
    || { echo "$loop has no direct I/O to $pod_disk" >&2; exit 1; }
  [[ ! -d "$pods" ]] || mv "$pods" "$pods.old-disk-$(date +%s)"
  mkdir -p "$pods"
  mount -t ext4 -o noatime,nobarrier,noauto_da_alloc,noinit_itable,nodiscard "$loop" "$pods"
  rmdir "$pods/lost+found"
  chmod 0750 "$pods"
  losetup -d "$loop"
  echo "pod folder on a disk of its own, $size on $loop"
}

take_pod_disk_back() {
  local loop
  umount "$pods" 2>/dev/null || true
  while read -r loop; do
    losetup -d "$loop" || true
  done < <(losetup -n -O NAME -j "$pod_disk" || true)
  rm -f "$pod_disk"
  mkdir -p "$pods"
}

give_pods_their_disk() {
  local size
  size="$(cat "$root/usr/local/etc/ci-box-pod-disk" 2>/dev/null || true)"
  if [[ -z "$size" ]]; then
    rm -f "$pod_disk"
  elif [[ -d "$pods" ]] && holds_mount "$pods"; then
    echo "POD DISK FAILED: the pod folder stays as it is" >&2
  elif ! timeout -k 10 120 bash "$0" pod-disk "$size"; then
    take_pod_disk_back
    echo "POD DISK FAILED: the pod folder stays on /, the lines above say why" >&2
  fi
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
    give_pods_their_disk
    systemctl start --no-block ci-box-sweep.service
    ;;
  pod-disk)
    make_pod_disk "$2"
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
