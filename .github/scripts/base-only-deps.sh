#!/usr/bin/env bash
set -euo pipefail

[[ $# -ge 3 ]] || { echo "usage: base-only-deps.sh BASE_LOCK HEAD_LOCK INSTALL_COMMAND..." >&2; exit 2; }
names() { grep -oE '^[A-Za-z0-9._-]+==[^ ;\\]+' "$1" | sort; }
base="$1" head="$2"
shift 2
mapfile -t only < <(comm -23 <(names "$base" | sed 's/==.*//' | sort -u) <(names "$head" | sed 's/==.*//' | sort -u))
[[ ${#only[@]} -gt 0 ]] || { echo "the base needs no package the head dropped"; exit 0; }
pins=()
for name in "${only[@]}"; do
  pins+=("$(names "$base" | grep -m 1 "^$name==")")
done
echo "the base still needs ${pins[*]}"
"$@" --no-deps "${pins[@]}"
