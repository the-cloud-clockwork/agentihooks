#!/usr/bin/env bash
set -euo pipefail

fixtures() {
  local scanner shebang interpreter=()
  scanner="$(type -P semgrep)"
  IFS= read -r shebang < "$scanner"
  read -r -a interpreter <<< "${shebang#\#!}"
  "${interpreter[@]}" - "$scanner" "$@" <<'PY'
import multiprocessing
import os
import runpy
import sys
from unittest.mock import patch

sys.argv = sys.argv[1:]
with patch.object(multiprocessing, "cpu_count", return_value=int(os.environ["CI_LAB_UNIT_SLOTS"])):
    runpy.run_path(sys.argv[0], run_name="__main__")
PY
}

semgrep() {
  local arg
  if [[ -z "${CI_LAB_UNIT_SLOTS:-}" ]]; then
    command semgrep "$@"
    return
  fi
  if [[ "${1:-}" == scan ]]; then
    command semgrep "$@" --jobs "$CI_LAB_UNIT_SLOTS"
    return
  fi
  for arg in "$@"; do
    if [[ "$arg" == --test || "$arg" == test ]]; then
      fixtures "$@"
      return
    fi
  done
  command semgrep "$@"
}

