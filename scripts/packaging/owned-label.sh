#!/usr/bin/env bash
set -euo pipefail

read -r stat < "/proc/$$/stat"
read -r -a fields <<< "${stat##*) }"
owned=(--label "agentihooks.owner=$(< /proc/sys/kernel/random/boot_id):$$:${fields[19]}")
