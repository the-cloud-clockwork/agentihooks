#!/usr/bin/env bash
set -euo pipefail

stop_runner() {
  local worker=$PPID listener
  listener=$(awk '/^PPid:/ {print $2}' "/proc/$worker/status")
  trap 'exit 1' INT TERM
  kill -INT "$listener" || true
  for _ in {1..30}; do
    sleep 1
  done
  kill -KILL "$worker"
}

refuse() {
  echo "::error title=Refused by these runners::$1 Pull requests from outside run on GitHub's machines only; no step of this job runs here."
  stop_runner
  exit 1
}

verdict() {
  jq -rs --arg event "${GITHUB_EVENT_NAME:-}" --arg id "${GITHUB_REPOSITORY_ID:-}" '
    def own: if type == "object" and .id != null and (.id | tostring) == $id then "own" else "outside" end;
    if length != 1 or (.[0] | type) != "object" or $event == "" or $id == "" then "unreadable"
    else .[0]
      | if .pull_request != null then .pull_request.head.repo | own
        elif .workflow_run != null then .workflow_run.head_repository | own
        elif .issue.pull_request != null then
          if .repository.private == true then
            if .repository.forks_count == 0 then "own" else "outside" end
          else "ask \(.issue.number | tonumber)" end
        elif $event | test("^(pull_request.*|workflow_run)$") then "unreadable"
        else "own" end
    end' "$1"
}

ask() {
  curl -qfsS --max-time 20 --retry 2 "${GITHUB_API_URL:?}/repos/${GITHUB_REPOSITORY:?}/pulls/$1" |
    jq -r --arg id "$GITHUB_REPOSITORY_ID" 'if (.head.repo.id | tostring) == $id then "own" else "outside" end'
}

answer=$(verdict "${GITHUB_EVENT_PATH:-/nonexistent}") || answer=unreadable
if [[ "$answer" == "ask "* ]]; then
  answer=$(ask "${answer#ask }") || answer=unreadable
fi

case "$answer" in
  own) echo "These runners take this job: no code from another repository in its event." ;;
  outside) refuse "This job belongs to a pull request whose code is not in this repository." ;;
  *) refuse "The event of this job cannot be read." ;;
esac
