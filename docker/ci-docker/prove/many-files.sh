#!/usr/bin/env bash
set -euo pipefail

docker exec -i sidecar sh -eu <<'EOF'
mkdir -p /tree /usual
for d in $(seq 100); do
  mkdir "/tree/$d"
  for f in $(seq 100); do echo "$f" > "/tree/$d/$f"; done
done
tar cf /tree.tar -C / tree
truncate -s 100G /usual.img
mke2fs -q -F -t ext4 -m 0 -b 4096 -O ^has_journal -E lazy_itable_init=1,nodiscard /usual.img
loop=$(losetup --find --show --direct-io=on --sector-size 4096 /usual.img)
mount -t ext4 -o noatime,nobarrier,noauto_da_alloc,noinit_itable,discard "$loop" /usual
losetup -d "$loop"
EOF
for round in $(seq 6); do
  for at in /var/lib/dind /usual; do
    start=$(date +%s%N)
    docker exec sidecar sh -euc '
      for n in 1 2 3 4; do
        (mkdir "$1/many$n" && tar xf /tree.tar -C "$1/many$n" && find "$1/many$n" -delete) &
      done
      wait
    ' sh "$at"
    echo "round $round, $at: 40000 files made and deleted in $((($(date +%s%N) - start) / 1000000)) ms"
  done
done
docker exec sidecar umount /usual
