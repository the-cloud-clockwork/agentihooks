#!/usr/bin/env bash
set -euo pipefail
config="${CI_BOX_CONFIG:-/config}"
host="${CI_BOX_HOST:-/host}"
proc="${CI_BOX_PROC:-/proc}"
ready="${CI_BOX_READY:-/tmp/ready}"
agent=k3s-agent.service
containerd=/var/lib/rancher/k3s/data/current/bin/containerd
containerd_config=/var/lib/rancher/k3s/agent/etc/containerd/config.toml
units=/etc/systemd/system
dropin=/var/lib/rancher/k3s/agent/etc/containerd/config-v3.toml.d/50-volatile.toml
stamp="$host/run/ci-box/containerd.sha256"
refused="$host/run/ci-box/refused.sha256"
files=(
  "throwaway /usr/local/etc/ci-box-throwaway 0644"
  "ci-box-boot.sh /usr/local/sbin/ci-box-boot 0755"
  "ci-box-boot.service $units/ci-box-boot.service 0644"
  "ci-box-sweep.service $units/ci-box-sweep.service 0644"
  "sysctls /etc/sysctl.d/95-ci-box.conf 0644"
  "96-ci-box-sync /etc/apt/apt.conf.d/96-ci-box-sync 0644"
)
every=("${files[@]}" "50-volatile.toml $dropin 0600")

say() { echo "$NODE_NAME: $*"; }
on_host() { nsenter -t 1 -m -u -i -n -p -- "$@"; }

put() {
  ! cmp -s "$config/$1" "$host$2" || return 0
  install -m "$3" "$config/$1" "$host$2.new"
  sync "$host$2.new"
  mv -f "$host$2.new" "$host$2"
  say "wrote $2"
}

make_durable() {
  local entry path targets=()
  for entry in "${every[@]}" "- $units/$agent.wants/ci-box-boot.service -"; do
    read -r _ path _ <<<"$entry"
    [[ -L "$host$path" || ! -e "$host$path" ]] || targets+=("$host$path")
    [[ ! -d "$host${path%/*}" ]] || targets+=("$host${path%/*}")
  done
  sync "${targets[@]}"
}

sysctls_are() {
  local key value
  while read -r key _ value; do
    [[ "$(< "$proc/sys/${key//.//}")" == "$value" ]] || return 1
  done < "$config/$1"
}

set_sysctls() {
  local key value
  while read -r key _ value; do echo "$value" > "$proc/sys/${key//.//}"; done < "$config/$1"
  say "set the values of $1"
}

in_full() {
  local option alloc=auto_da_alloc commit=commit=5 atime=atime,relatime
  for option in ${1//,/ }; do
    case "$option" in
      auto_da_alloc | noauto_da_alloc) alloc="$option" ;;
      commit=*) commit="$option" ;;
      noatime) atime=noatime ;;
      relatime) atime=atime,relatime ;;
    esac
  done
  echo "$alloc,$commit,$atime"
}

root_is() {
  [[ "$(in_full "$(awk '$2 == "/" { options = $4 } END { print options }' "$proc/1/mounts")")" == "$(in_full "$1")" ]]
}

remount_root() {
  ! root_is "$1" || return 0
  on_host mount -o "remount,$(in_full "$1")" /
  say "remounted / with $(in_full "$1")"
}

containerd_reads_volatile() {
  on_host "$containerd" -c "$1" config dump | awk '
    /^[ \t]*\[/ { inside = index($0, "io.containerd.snapshotter.v1.overlayfs") }
    inside && /mount_options/ && /volatile/ { found = 1 }
    END { exit !found }'
}

agent_runs_with() { [[ "$(cat "$stamp" 2>/dev/null)" == "$(sha256sum < "$1")" ]]; }

restart_agent_with() {
  say "restarting $agent for the containerd setting"
  on_host timeout 180 systemctl restart "$agent" || return 1
  mkdir -p "${stamp%/*}"
  sha256sum < "$1" > "$stamp"
}

take_dropin_back() {
  rm -f "$host$dropin"
  make_durable
  mkdir -p "${refused%/*}"
  sha256sum < "$config/50-volatile.toml" > "$refused"
}

volatile_on() {
  local new="$config/50-volatile.toml"
  if cmp -s "$new" "$host$dropin" && agent_runs_with "$new"; then return 0; fi
  if [[ "$(cat "$refused" 2>/dev/null)" == "$(sha256sum < "$new")" ]]; then
    say "FAILED: this box refused the containerd setting, tried again after a reboot or once it was turned off" >&2
    exit 1
  fi
  containerd_reads_volatile /dev/stdin < "$new" \
    || { say "FAILED: containerd does not read the volatile setting" >&2; exit 1; }
  put 50-volatile.toml "$dropin" 0600
  make_durable
  if ! containerd_reads_volatile "$containerd_config" 2>/dev/null; then
    take_dropin_back
    say "FAILED: the setting does not work with this box's own containerd config, taken back" >&2
    exit 1
  fi
  restart_agent_with "$new" && return 0
  take_dropin_back
  restart_agent_with /dev/null || say "$agent did not come back without the setting either" >&2
  say "FAILED: $agent did not come back with the containerd setting, taken back" >&2
  exit 1
}

boot_unit_is() { [[ "$(on_host systemctl "is-$1" ci-box-boot.service 2>/dev/null)" == "$1" ]]; }

turn_on() {
  local entry name path mode
  for entry in "${files[@]}"; do
    read -r name path mode <<<"$entry"
    put "$name" "$path" "$mode"
  done
  on_host systemctl daemon-reload
  on_host systemctl enable ci-box-boot.service
  on_host systemctl start ci-box-boot.service
  make_durable
  volatile_on
  sysctls_are sysctls || { on_host sync; set_sysctls sysctls; }
  remount_root "$ROOT_MOUNT"
}

on_is_in_place() {
  local entry name path
  for entry in "${every[@]}"; do
    read -r name path _ <<<"$entry"
    cmp -s "$config/$name" "$host$path" || { say "$path differs" >&2; return 1; }
  done
  agent_runs_with "$config/50-volatile.toml" || { say "$agent did not restart with the setting" >&2; return 1; }
  sysctls_are sysctls || { say "a kernel value differs" >&2; return 1; }
  root_is "$ROOT_MOUNT" || { say "/ is not mounted with $ROOT_MOUNT" >&2; return 1; }
  { boot_unit_is enabled && boot_unit_is active; } || { say "the boot unit is not on" >&2; return 1; }
}

turn_off() {
  local entry path left=()
  sysctls_are sysctl-defaults || set_sysctls sysctl-defaults
  remount_root ""
  if [[ -e "$host$dropin" ]]; then
    mkdir -p "${stamp%/*}"
    [[ -e "$stamp" ]] || sha256sum < "$host$dropin" > "$stamp"
    rm -f "$host$dropin"
  fi
  [[ ! -e "$stamp" ]] || agent_runs_with /dev/null || restart_agent_with /dev/null
  rm -f "$refused"
  for entry in "${every[@]}"; do
    read -r _ path _ <<<"$entry"
    [[ ! -e "$host$path" && ! -e "$host$path.new" ]] || left+=("$host$path" "$host$path.new")
  done
  (( ${#left[@]} )) || return 0
  if [[ -e "$host$units/ci-box-boot.service" ]]; then
    on_host sync
    on_host systemctl start ci-box-sweep.service
    on_host systemctl disable --now ci-box-boot.service
    on_host rm -rf /var/lib/ci-box
  fi
  rm -f "${left[@]}"
  on_host systemctl daemon-reload
  make_durable
}

off_is_in_place() {
  local entry path
  for entry in "${every[@]}"; do
    read -r _ path _ <<<"$entry"
    [[ ! -e "$host$path" ]] || { say "$path is still there" >&2; return 1; }
  done
  sysctls_are sysctl-defaults || { say "a kernel value is not at its default" >&2; return 1; }
  root_is "" || { say "/ is not mounted with its default options" >&2; return 1; }
  ! boot_unit_is enabled || { say "the boot unit is still on" >&2; return 1; }
}

clear_drive_error() {
  [[ "$(on_host journalctl -kq --since "@$1")" == *"Cannot mount volatile when upperdir has an unseen error"* ]] || return 0
  on_host sync -f / || true
  say "DRIVE WRITE ERROR: the kernel refused new containers. Cleared with one sync. Check the drive." >&2
}

sync_young_host_files() {
  on_host find /etc /usr/local /var/lib/rancher/k3s/data -xdev -type f -mmin -20 -exec sync {} + \
    || say "could not sync every new host file" >&2
}

pause() {
  sleep 600 &
  wait $!
}

if [[ "$ENABLED" == true ]]; then mode=on; else mode=off; fi
"turn_$mode"
"${mode}_is_in_place" || exit 1
touch "$ready"
say "settings in place, enabled=$ENABLED"
trap 'exit 0' TERM
looked=$(( $(date +%s) - 600 ))
while true; do
  awk '$3 == "overlay" && /snapshotter.v1.overlayfs/ { if (/volatile/) v++; else p++ }
    END { print "container mounts: volatile " v + 0 ", plain " p + 0 }' "$proc/1/mounts"
  if [[ "$mode" == on ]]; then
    clear_drive_error "$looked"
    sync_young_host_files
  fi
  looked="$(date +%s)"
  pause
  "${mode}_is_in_place" || exit 1
done
