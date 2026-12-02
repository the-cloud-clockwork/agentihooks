#!/usr/bin/env bash
set -euo pipefail

api() {
  case "$1" in
    ce/*|qualitygates/project_status*) token="$SONAR_TOKEN" ;;
    *) token="$SONAR_READ_TOKEN" ;;
  esac
  curl --fail --silent --show-error --max-time 30 -H "Authorization: Bearer $token" "http://127.0.0.1:9000/api/$1"
}

case "$1" in
  baseline)
    mode="$2"
    [[ "$mode" == control || "$mode" == quota ]]
    api 'project_analyses/search?project=agentihooks&branch=dev&ps=1' > "$mode-before-base.json"
    jq -e '.analyses | length > 0' "$mode-before-base.json"
    ;;
  scan)
    mode="$2"
    [[ "$mode" == control || "$mode" == quota ]]
    [[ "$mode" != quota ]] || export SONAR_SCANNER_JAVA_OPTS="$SONAR_SCANNER_JAVA_OPTS -XX:ActiveProcessorCount=$SONAR_THREADS"
    args=(-Dsonar.projectBaseDir=. "-Dsonar.scm.revision=$SONAR_SOURCE_SHA" "-Dsonar.python.analysis.threads=$SONAR_THREADS" "-Dsonar.pullrequest.key=$SONAR_PR" "-Dsonar.pullrequest.branch=$SONAR_PR" -Dsonar.pullrequest.base=dev)
    [[ ! -x "${SONAR_NODE:-}" ]] || args+=("-Dsonar.nodejs.executable=$SONAR_NODE")
    "$SCANNER" "${args[@]}" 2>&1 | tee "$mode-scanner.log"
    if grep -E 'Cannot read coverage report|Line [0-9]+ is out of range' "$mode-scanner.log"; then
      echo '::error::The scanner did not import the fixed coverage input.'
      exit 1
    fi
    ;;
  snapshot)
    mode="$2"
    [[ "$mode" == control || "$mode" == quota ]]
    task=$(sed -n 's/^ceTaskId=//p' .scannerwork/report-task.txt)
    [[ -n "$task" ]]
    for attempt in {1..120}; do
      api "ce/task?id=$task" > "$mode-task.json"
      status=$(jq -er .task.status "$mode-task.json")
      [[ "$status" == PENDING || "$status" == IN_PROGRESS ]] || break
      sleep 1
    done
    [[ "$status" == SUCCESS ]]
    analysis=$(jq -er .task.analysisId "$mode-task.json")
    api "qualitygates/project_status?analysisId=$analysis" > "$mode-gate.json"
    jq -e '.projectStatus.status == "OK"' "$mode-gate.json"
    api "measures/component?component=agentihooks&pullRequest=$SONAR_PR&metricKeys=coverage,new_coverage,ncloc,lines,new_lines,bugs,vulnerabilities,code_smells,duplicated_lines_density,security_hotspots,new_bugs,new_vulnerabilities,new_code_smells,new_duplicated_lines_density,new_security_hotspots_reviewed" > "$mode-measures.json"
    for collection in issues hotspots; do
      page=1
      while true; do
        api "$collection/search?projectKey=agentihooks&componentKeys=agentihooks&pullRequest=$SONAR_PR&ps=500&p=$page" > "$mode-$collection-$page.json"
        total=$(jq -er '.paging.total // .total' "$mode-$collection-$page.json")
        count=$(jq -er --arg collection "$collection" '.[$collection] | length' "$mode-$collection-$page.json")
        expected=$((total - (page - 1) * 500))
        (( expected <= 500 )) || expected=500
        [[ "$count" == "$expected" ]]
        (( page * 500 < total )) || break
        page=$((page + 1))
      done
      jq -s --arg collection "$collection" '[.[] | .[$collection][]]' "$mode-$collection-"*.json > "$mode-$collection.json"
    done
    api 'project_analyses/search?project=agentihooks&branch=dev&ps=1' > "$mode-base.json"
    api 'qualityprofiles/search?project=agentihooks' > "$mode-profiles.json"
    jq -e '.analyses | length > 0' "$mode-base.json"
    jq -e '.profiles | length > 0' "$mode-profiles.json"
    before=$(jq -er '.analyses[0].key' "$mode-before-base.json")
    after=$(jq -er '.analyses[0].key' "$mode-base.json")
    [[ "$before" == "$after" ]] || { echo '::error::The baseline changed during the scan.'; exit 1; }
    git rev-parse HEAD > "$mode-inputs"
    sha256sum coverage.xml sonar-project.properties >> "$mode-inputs"
    if [[ -f lcov.info ]]; then sha256sum lcov.info >> "$mode-inputs"; fi
    jq -n --slurpfile gate "$mode-gate.json" --slurpfile measures "$mode-measures.json" \
      --slurpfile issues "$mode-issues.json" --slurpfile hotspots "$mode-hotspots.json" \
      --slurpfile base "$mode-base.json" --slurpfile profiles "$mode-profiles.json" --rawfile inputs "$mode-inputs" \
      '{gate: ($gate[0].projectStatus | {status, conditions: (.conditions | sort_by(.metricKey))}),
        measures: ($measures[0].component.measures | sort_by(.metric)),
        issues: ($issues[0] | map({component, line, textRange, rule, message, type, severity, status, resolution}) | sort_by(tojson)),
        hotspots: ($hotspots[0] | map({component, line, message, securityCategory, vulnerabilityProbability, status, resolution}) | sort_by(tojson)),
        baseline: ($base[0].analyses[0] | {key, revision}),
        profiles: ($profiles[0].profiles | map({key, language, name, activeRuleCount, rulesUpdatedAt}) | sort_by(.key)), inputs: $inputs}' > "$mode.json"
    ;;
  compare)
    diff -u <(jq -S . control.json) <(jq -S . quota.json)
    ;;
  *) exit 2 ;;
esac
