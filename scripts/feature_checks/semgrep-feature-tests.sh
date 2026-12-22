#!/usr/bin/env bash
set -euo pipefail

repo="the-cloud-clockwork/agentihooks"
run_id="${1:-}"
if [[ -z "$run_id" ]]; then
    run_id="$(gh api "repos/$repo/actions/workflows/test.yml/runs?event=pull_request&status=completed&per_page=1" --jq '.workflow_runs[0].id // error("No completed pull request Tests run")')"
fi

jobs="$(gh api "repos/$repo/actions/runs/$run_id/jobs?per_page=100" --paginate)"
if [[ "$jobs" == *'"semgrep / feature-tests / admission"'* ]]; then
    python3 -m scripts.ci_budget.jobs "repos/$repo/actions/runs/$run_id/jobs" --page-size 100 \
        | jq -es '
            [.[] | select(.name == "semgrep / feature-tests" and .protected == true)] as $jobs
            | ($jobs | length) > 0 and all($jobs[]; .conclusion == "success")
        '
    exit
fi

jq -es '
        [.[].jobs[] | select(any(.steps[]?; .name == "Operator feature regressions and passing fixtures"))] as $jobs
        | ($jobs | length) > 0 and all($jobs[];
            .conclusion == "success" and
            all(.steps[] | select(.name == "Operator feature regressions and passing fixtures"); .conclusion == "success"))
    ' <<< "$jobs"
