# Example values

## Separate hive herdr

`workers.herdr.enabled` defaults to false. Enabling it adds one small Deployment
beside the hive workers, using their image and placement. It overrides the worker
entrypoint, starts public-key SSH on port 2222, and runs
`python -m scripts.swarm_v2.herdr.hive_session --hive CODE`. Its ephemeral HOME
and `HIVE_HERDR_HOME` are `/home/worker`; no hive home, join credential, account
environment or service-account token is mounted. It requests 100m CPU. Its memory
is `baseMemoryMi` plus `memoryPerAgentMi` for each of the hive's `maxAgents`,
because it runs one viewer per agent: 704 MiB for 16 agents by default. Worker
readiness, rolling update and disruption budget remain unchanged.

Set `hiveCode` to the full canonical name, such as `hive-8k2g`, and provide two distinct existing Secrets.
`serverSecret.name` contains `host_key` and `authorized_keys` for the computer.
Keep `host_key` unchanged across pod replacement. `clientSecret.name` contains
`worker_key`, `worker_key.pub` and `known_hosts`; this key is unique to this hive.
The helper receives only the private identity and known hosts, while the worker
pods receive only its public key beside their existing authorized keys. The
supervisor uses strict host-key checking and explicit ordinal-to-pod SSH targets.

`store.secretName` and `store.key` reference only the existing records endpoint
as `AGENTIHOOKS_BUS_URL`, with `AGENTIHOOKS_BUS=nats`. For authenticated NATS,
`store.credentialsKey` selects a dedicated service credential in the same Secret
as `AGENTIHOOKS_BUS_CREDENTIALS`; keep account logins and hub signing keys out.
Use the certified hostname in a `tls://` URL for TLS with system trust.
Set the store's `namespace`, `podLabels` and single
`port`; configure `dns.namespace` and `dns.podLabels` if cluster DNS differs from
the defaults. Egress permits only same-hive worker SSH, that DNS service on
TCP/UDP 53 and the selected store. Worker ingress admits only this helper's SSH.

The helper Service defaults to `LoadBalancer`. Set its
`service.loadBalancerSourceRanges` to the computer's source network and any
provider annotations in `service.annotations`. Its pod ingress admits port 2222;
the Service restricts external sources because cluster-mode load balancing can
hide the original client address. `ClusterIP` is available for internal proof
clusters. Additional `workers.hives` entries supply their own complete `herdr`
configuration, canonical code and distinct server and client Secrets.

The first live hive-five activation remains held for the front door's word.

## Installation examples

`examples/` holds a values file for each way to install the chart, each rendered and checked by the chart proof:

| File | Installs |
|---|---|
| `hub.yaml` | the ledger and controller with the event hub, all on the bundled NATS, which also keeps the swarm's keys |
| `hive-only.yaml` | one worker hive that joins a swarm installed elsewhere, without NATS |
| `external-nats.yaml` | the hub on a NATS outside the release |

# Ledger cache home

The ledger stores regenerable entry and export caches in a memory volume at
`/run/agentihooks`, selected by `AGENTIHOOKS_HOME`. Set `ledger.cache.sizeLimit`
to bound that volume; its default is `512Mi`. The persistent data claim at
`/data` and the authoritative database retain their existing storage.

A replacement pod rebuilds its caches from the database. Memory files count
against the container memory limit, and atomic replacement can hold both old
and staged cache files. The default memory request remains `512Mi`; the default
limit is `2560Mi`, preserving the prior two GiB process allowance with a full
cache. Installations that override the memory limit must allow for both.

# Join a hive with one invite

`agentihooks hive join /path/to/invite` enrolls a machine with the private member
invite file issued by `agentihooks hive invite`. The hub operator supplies
`--bus-url` with the NATS address the member reaches. The invite contains the hive
endpoint, member identity, ledger credential and connection addresses. Join
refreshes the member through HTTPS and saves its NATS credentials in
private files under the agentihooks home. Keep the invite private; do not source it.

Kubernetes uses the same file through an existing Secret:

```bash
kubectl create secret generic hive-invite --from-file=invite=/path/to/invite
helm upgrade --install hive oci://ghcr.io/the-cloud-clockwork/charts/agentihooks-swarm \
  -f examples/hive-only.yaml
```

The example deploys one worker hive and no hub or NATS server. Worker startup runs
the same join command before accepting work; failed enrollment stops startup.
Use a separate invite and release for every hive. Provider and GitHub credentials
remain separate Secret references. For a private hub CA, set `workers.caSecret`;
on a machine, set `SSL_CERT_FILE` to a trusted CA bundle before joining.

# Bundled NATS chart

The pinned NATS chart archive is committed under `charts/` and checked against `deploy/helm/agentihooks-swarm-deps.sha256`, so releases and proofs never fetch the upstream chart index. To move the pin, update the version in `Chart.yaml`, then from the repository root:

```bash
git rm deploy/helm/agentihooks-swarm/charts/nats-*.tgz
helm pull nats --repo https://nats-io.github.io/k8s/helm/charts/ --version <version> --destination deploy/helm/agentihooks-swarm/charts
sha256sum deploy/helm/agentihooks-swarm/charts/nats-<version>.tgz
```

Write the digest file only after the printed digest equals the `digest` of that version in the upstream `index.yaml`:

```bash
sha256sum deploy/helm/agentihooks-swarm/charts/nats-<version>.tgz > deploy/helm/agentihooks-swarm-deps.sha256
git add deploy/helm/agentihooks-swarm/charts deploy/helm/agentihooks-swarm-deps.sha256
```

# Worker GitHub authentication

Choose `workers.githubAuth.mode` and an existing Secret. GitHub credentials are selected by key reference; never put their values in Helm values.

For a GitHub token with access to the configured repositories and private bundle:

```yaml
workers:
  githubAuth:
    mode: token
    secretName: hive-github
    tokenKey: token
```

For a GitHub App installed on those repositories, with Contents, Pull requests and Workflows write permissions:

```yaml
workers:
  githubAuth:
    mode: app
    secretName: hive-github
    appIdKey: app-id
    installationIdKey: installation-id
    privateKeyKey: private-key
```

The three App keys contain the App id, installation id and PEM private key. An ExternalSecret can select them from an existing secret manager record. The chart selects only the keys for the chosen mode. Existing installations using `workers.envFromSecrets` can leave `secretName` empty and provide the corresponding standard environment names: `GITHUB_TOKEN`, or `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID` and `GITHUB_APP_PRIVATE_KEY`.

The shared Python API `scripts.github_app.GitHubAppAuth().get_token()` mints installation credentials and caches them in memory until five minutes before expiry. Its optional repository argument retains the worker's single repository Contents write restriction. Unscoped hive tokens inherit the App installation's grants.

`agentihooks github-app token` prints a current token for command substitution. `agentihooks github-app exec COMMAND ...` exports `GH_TOKEN`, `GITHUB_TOKEN` and git credential helper settings into that process tree. `agentihooks github-app credential get` implements Git's credential protocol for GitHub HTTPS only; store and erase persist nothing. These commands default to App mode unless `HIVE_GITHUB_AUTH_MODE=token` explicitly selects the supplied token.

Hive startup and native agent launch mint App credentials before starting their child processes. Git credential requests and the worker image's `gh` wrapper request current credentials again, so agents running beyond an hour continue to authenticate. Minted credentials stay in process memory and environment; generated launchers and git configuration hold only helper commands. An App failure refuses authentication and never selects token mode automatically.
