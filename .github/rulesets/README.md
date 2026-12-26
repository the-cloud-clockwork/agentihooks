# Repository rulesets

These JSON files are update payloads for the existing repository rulesets,
using the [GitHub REST API](https://docs.github.com/en/rest/repos/rules#update-a-repository-ruleset).
They contain writable settings only.

`dev-no-delete.json` and `dev-history.json` both protect `dev` with the same
three rules: no deletion, no force push and linear history. Work lands on
`dev` by direct push, so neither file holds a merge queue, a pull request rule
or a required check, and `tests/test_rulesets.py` refuses one.
Both files list bypass actors in `pull_request` mode: `dev-no-delete` the
repository admin role (`RepositoryRole` 5) and the agenticore GitHub App
(`Integration`, its app id from the OpenBao `k8s/agenticore` field
`GITHUB_APP_ID`), `dev-history` only the admin role. A direct push gets no
bypass from that mode.

`main-prod-lockdown.json` protects `main` with the same three rules, a pull
request rule and the required check `Gate — Required`, and has no bypass
actors. The check must come from the `tcc-main-ci` App, `integration_id`
5243008. The CI lab posts it on the snapshot commit the promotion workflow
opens as the promotion pull request head, so promotion cannot merge with the
grade missing, pending or red. The lab is its only producer;
`python -m scripts.ci_wiring` is red with two producers or none.

The two dev files and `main-prod-lockdown.json` are frozen gate files: announce
the new bytes with `python -m scripts.ci_frozen announce`, then land them.

The antoncore `Organization secrets and dev rulesets` workflow is disabled
since 14 December 2026. Of these files it applies only
`main-prod-lockdown.json` and reads it back; it leaves the two dev files out.
Its reconcile script accepts the agentihooks `dev-no-delete.json` without a
required check only when it holds exactly the three `dev` rules named above, and
`dev-history.json` must then hold the same three. It refuses any other dev file
without a required check before it writes.
Agents cannot mutate remote rulesets.

Verify the effective rules and bypass lists:

```bash
gh api repos/The-Cloud-Clockwork/agentihooks/rules/branches/dev
gh api repos/The-Cloud-Clockwork/agentihooks/rules/branches/main
gh api repos/The-Cloud-Clockwork/agentihooks/rulesets/16090886 --jq .bypass_actors
gh api repos/The-Cloud-Clockwork/agentihooks/rulesets/25468405 --jq .bypass_actors
gh api repos/The-Cloud-Clockwork/agentihooks/rulesets/15122747 --jq .bypass_actors
```

The dev response must hold only `deletion`, `non_fast_forward` and
`required_linear_history`, once from each of the two rulesets. The main bypass
list is empty.

## Release environments and version tags

`version-tags.json` is a create payload for a tag ruleset: a `v*` tag cannot
be moved, force pushed or deleted. Creation stays open because the release
workflow pushes its tag with the workflow token, which a ruleset cannot list
as a bypass actor.

`../environments/*.json` hold the deployment environments. `release` deploys
only from `dev`, so a promotion started from any other ref is refused
before a step runs. `pypi` deploys only from `main` and `v*` tags and keeps
the operator as required reviewer; `publish-pypi.yml` uses no other
environment. Apply as the operator:

```bash
gh api \
  --method POST \
  repos/The-Cloud-Clockwork/agentihooks/rulesets \
  --input .github/rulesets/version-tags.json
for env in release pypi; do
  jq .environment ".github/environments/$env.json" | gh api \
    --method PUT \
    "repos/The-Cloud-Clockwork/agentihooks/environments/$env" \
    --input -
  jq -c '.deployment_branch_policies[]' ".github/environments/$env.json" |
    while read -r policy; do
      gh api \
        --method POST \
        "repos/The-Cloud-Clockwork/agentihooks/environments/$env/deployment-branch-policies" \
        --input - <<< "$policy"
    done
done
```

A live policy not in the file is removed by its id. The `main` policy the
operator added to `release` for the old publish gate goes once this merges:

```bash
gh api \
  --method DELETE \
  repos/The-Cloud-Clockwork/agentihooks/environments/release/deployment-branch-policies/62304415
```

Verify:

```bash
gh api repos/The-Cloud-Clockwork/agentihooks/environments/release/deployment-branch-policies --jq '.branch_policies[]|{name,type}'
gh api repos/The-Cloud-Clockwork/agentihooks/environments/pypi/deployment-branch-policies --jq '.branch_policies[]|{name,type}'
gh api repos/The-Cloud-Clockwork/agentihooks/rulesets --jq '.[]|select(.target=="tag")|{id,name,enforcement}'
```
