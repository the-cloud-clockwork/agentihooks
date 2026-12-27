---
title: Hosted ledger auth
parent: Reference
nav_order: 25
---

# Hosted ledger auth

The ledger server and the ledger API service decide who each real HTTP request acts for in `ledger_authority.caller`. The page server, the `/api/v1` GET routes the ledger server answers, the `/api/v1` write routes the ledger API service answers, routing settings and proof credentials all go through it. `SWARM_AUTH_MODE` selects the mode. An `agentihooks ledger` command, the swarm tick, the hub and a hive's agents run the same route code in process against the shared ledger database instead of sending an HTTP request, so no credential in this page applies to them: the call is judged by the pinned agent name or by `database_ledger.acting`, never refused for a missing or wrong token. Only the page's own reads and writes, the live event stream (`agentihooks ledger watch`), a `/healthz` probe and a proof ledger's own controls still travel as HTTP and carry these credentials.

| Variable | Mode | Meaning |
|---|---|---|
| `SWARM_AUTH_MODE` | both | `edge` for the hosted service. Unset or any other value is `local`. |
| `SWARM_ACCESS_TEAM` | edge | Cloudflare Access team name (`anton`) or team domain (`anton.cloudflareaccess.com`, with or without `https://`). |
| `SWARM_ACCESS_AUD` | edge | The Access application audience tag. |
| `SWARM_SECRET` | edge | Server secret that agent tokens are derived from. Delivered as a secret, never committed. |

## Local mode

Today's behaviour. The token inside each ledger page is the operator credential. An agent's token is the HMAC of that page token over the ledger slug and the agent name, sent as `X-Ledger-Token` with `X-Ledger-Agent`. Hive tokens (`hive.` prefix) are checked against Redis.

## Edge mode

The server never accepts the page token.

- **Operator.** Cloudflare Access adds `Cf-Access-Jwt-Assertion` to every request it lets through. The server fetches the team's signing keys from `https://<team domain>/cdn-cgi/access/certs` and caches them. It accepts the assertion only when all of these hold:
  - it is signed RS256 by one of those keys;
  - it names `SWARM_ACCESS_AUD` as audience and the team domain as issuer;
  - it carries `iat`, and an `exp` that has not passed.

  A browser that passed the Access login therefore reaches the page and the API as the operator. A missing team or audience refuses every assertion, and so does a certs read that fails.
- **Agents.** Two ways in:
  - `X-Ledger-Token` set to `HMAC-SHA256(SWARM_SECRET, "<slug>\n<agent name>")` in hex (`ledger_authority.agent_token(secret, slug, name)`), sent with `X-Ledger-Agent`. A remote client passes it through `AGENTIHOOKS_LEDGER_AGENT_TOKEN`.
  - A hive member's `hive.` token from `POST /api/v1/ledgers/<slug>/agent-token`, which keeps its Redis check.

  Without `SWARM_SECRET`, only hive tokens are accepted.
- **Machine clients outside the tailnet** also need the Cloudflare service token headers to get past Access. Those headers do not make the request the operator; it is the agent token that names who acts.
- **The swarm tick** sends `X-Ledger-Tick` set to `<expires>.<signature>`: `expires` is a Unix time, and `signature` is `HMAC-SHA256(SWARM_SECRET, "ledger-tick:<slug>:<expires>")` in hex (`ledger_authority.tick_token`). The server accepts it as the operator when `expires` lies in the next 900 seconds and the signature matches. A request that carries the header is judged on it alone: a wrong tick credential is refused even when an Access assertion or agent token rides along. The tick reads the secret from `SWARM_SECRET`, or from OpenBao record `k8s/swarm`, field `SWARM_SECRET`, when `OPENBAO_URL` and `OPENBAO_TOKEN` are set, and removes `SWARM_SECRET` from its own environment before it spawns agents.

In edge mode the server tries the credentials in this order and stops at the first that applies: `X-Ledger-Tick`, then `Cf-Access-Jwt-Assertion`, then `X-Ledger-Token` with `X-Ledger-Agent`. A `hive.` token goes to the Redis check; any other token is compared with the derived agent token. The `/api/v1/ledgers/<slug>` routes still accept `X-Controller-Credential` when every one of those is refused.

A refused credential on `/api/v1/ledgers/<slug>` answers `403` with error code `forbidden` and the message `Missing or wrong ledger credential`. The same code with `Host not allowed` means the request's `Host` is missing from `SWARM_PUBLIC_URL` and `SWARM_ALLOWED_HOSTS`.

## Configuration

### Local compose, no public ledger

Leave `SWARM_AUTH_MODE` unset. The page token stays the operator credential and agents derive their tokens from it, as on a workstation. See [Deployment modes](deployment-modes.md#no-public-ledger).

### Hosted server

Put the ledger behind a Cloudflare Access application, then give the server its team, the application audience tag and the server secret:

```bash
SWARM_AUTH_MODE=edge
SWARM_ACCESS_TEAM=<team>                       # or <team>.cloudflareaccess.com
SWARM_ACCESS_AUD=<Access application audience tag>
SWARM_SECRET="$SWARM_SECRET"                   # from your secret store, never committed
```

The audience tag is on the Access application's overview page in the Cloudflare dashboard. It is not a secret; `SWARM_SECRET` is, and anyone holding it can act as every agent and as the tick.

On Anton the antoncore `swarm` chart sets the three non-secret variables in its values. `SWARM_SECRET` is generated once by an External Secrets `Password` generator, pushed to OpenBao record `k8s/swarm` with `updatePolicy: IfNotExists`, and read back into the `swarm-secrets` Kubernetes secret that the pod loads. Rotating it means writing a new value to that OpenBao field. Once the pod runs with the new value, every derived agent token and tick credential changes with it, so running agents need their tokens derived again.

### Workstation agent

A workstation agent that talks to the hosted ledger needs only environment; [Clients](#clients) describes each variable:

```bash
SWARM_URL=https://swarm.example.com
AGENTIHOOKS_LEDGER_AGENT_TOKEN="$AGENT_TOKEN"            # or SWARM_SECRET, to derive it
SWARM_ACCESS_CLIENT_ID="$SWARM_ACCESS_CLIENT_ID"         # off the tailnet only
SWARM_ACCESS_CLIENT_SECRET="$SWARM_ACCESS_CLIENT_SECRET"
```

Workstation agents get the Access service token without any of it written to a file. `agentihooks access env` reads OpenBao record `cloudflare-access-service-token` (fields `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET`; `AGENTIHOOKS_ACCESS_TOKEN_PATH` moves it) with `OPENBAO_URL` and `OPENBAO_TOKEN`, and prints the two `SWARM_ACCESS_*` exports. It also reads record `k8s/gateway-tools` field `LITELLM_KEY`, the reference the cluster's ExternalSecret uses, and prints it as `AGENTIHOOKS_INSTRUCTION_REGISTER_KEY` unless the environment already holds that key; see [Instructions register engine](instruction-register-engine.md#configure-gateway-and-redis). Every launcher `init-agent` writes evaluates it right after sourcing the operator's env files, and so does the shell block `agentihooks init` writes, beside `accounts env`. A record that is missing or lacks a field exports nothing and leaves the other record's exports in place. OpenBao unset prints nothing; an unreachable OpenBao is asked once, within 3 seconds, and says so on stderr. The credential guard refuses a tool call that runs the command, its module or its `main` and `values` functions outside `eval "$(agentihooks access env)"`. It matches command text, so a call that hides those names can still print the values.

## Usage

Derive an agent token for one ledger and one name, with the secret in the environment:

```bash
python3 -c 'import hashlib, hmac, os, sys
print(hmac.new(os.environ["SWARM_SECRET"].encode(), f"{sys.argv[1]}\n{sys.argv[2]}".encode(), hashlib.sha256).hexdigest())' \
  my-ledger engineer@abc123-0001
```

or from Python, `ledger_authority.agent_token(os.environ["SWARM_SECRET"], "my-ledger", "engineer@abc123-0001")`. The token is bound to both the slug and the name: it is refused on another ledger and with another `X-Ledger-Agent`.

Read a ledger as that agent:

```bash
curl -sS https://swarm.example.com/api/v1/ledgers/my-ledger \
  -H "X-Ledger-Agent: engineer@abc123-0001" \
  -H "X-Ledger-Token: $AGENT_TOKEN" \
  -H "CF-Access-Client-Id: $SWARM_ACCESS_CLIENT_ID" \
  -H "CF-Access-Client-Secret: $SWARM_ACCESS_CLIENT_SECRET" \
  -H "User-Agent: agentihooks-swarm"
```

Writes made this way carry the agent's name; the server refuses an operation whose `by` names someone else.

The operator opens `https://swarm.example.com/<slug>` in a browser, signs in through Access, and acts as the operator on the page and the API. No ledger token is needed.

## Limitations

- Edge mode accepts only RS256 assertions from the configured team; it does not read Access identity claims, so every identity the Access policy lets through acts as the operator. Restrict the Access policy to the operator.
- The tick credential and agent tokens share `SWARM_SECRET`; there is no per agent revocation short of rotating it.
- The server keeps one key client per certs URL for the life of the process and caches the signing keys it fetched; a certs read times out after 10 seconds.

## Troubleshooting

| Symptom | Cause | Check |
|---|---|---|
| The browser gets `403 forbidden` after the Access login | `SWARM_ACCESS_TEAM` or `SWARM_ACCESS_AUD` is unset or wrong, or the server cannot reach `https://<team domain>/cdn-cgi/access/certs` | Compare the audience tag with the Access application; fetch the certs URL from inside the pod |
| Any client gets `403 forbidden` with `Host not allowed` | The address the client used is not an allowed host | Add the host to `SWARM_ALLOWED_HOSTS`; on the `agentihooks-swarm` chart, add it to `ledger.allowedHosts` |
| Hive agents get `403 forbidden` on every ledger read and write after `ledger.publicUrl` moved to a public route, while browser and workstation clients still work | Hives reach the ledger at an internal address that the chart no longer allows | List that address, with its port, in `ledger.allowedHosts`; see [Host names the ledger answers](../getting-started/kubernetes-quick-start.md#host-names-the-ledger-answers) |
| An agent gets `403 forbidden` | Token derived for another slug or name, the server has no `SWARM_SECRET`, or the secret was rotated | Re-derive the token from the current secret with the exact slug and `X-Ledger-Agent` value |
| An agent that worked locally is refused once `SWARM_URL` is set | A page-derived token; remote clients never use it | Set `AGENTIHOOKS_LEDGER_AGENT_TOKEN` or `SWARM_SECRET` |
| A machine client gets Cloudflare error 1010 | Python's default user agent | Send `User-Agent: agentihooks-swarm`; the agentihooks clients already do |
| A machine client gets the Access login page | Missing service token headers | Set `SWARM_ACCESS_CLIENT_ID` and `SWARM_ACCESS_CLIENT_SECRET` |
| The tick's writes are refused | Clock skew beyond the 900 second window, or the tick holds a different secret than the server | Check the host clock and the secret source the tick reads |

## Clients

A workstation swarm, its agents and the ledger hooks reach a hosted ledger by environment alone.

| Variable | Meaning |
|---|---|
| `SWARM_URL` | Address of the hosted ledger, such as `https://swarm.example.com`. Set, it makes every ledger client remote, as any non-local `AGENTIHOOKS_DEPLOYMENT` already does: the CLI, the swarm tick and the session hook never start or restart a local ledger server. In a session bound to a swarm (`AGENTIHOOKS_SWARM`), it makes only that swarm's ledger remote; a call for another slug is remote only when `LEDGER_URL` or the deployment mode says so, and then still goes to `SWARM_URL`, even when `LEDGER_URL` is set, because `SWARM_URL` wins the address. `LEDGER_URL` remains the fallback; set with no `AGENTIHOOKS_DEPLOYMENT`, it also makes the client remote, and only `AGENTIHOOKS_DEPLOYMENT=local` keeps it local. |
| `AGENTIHOOKS_LEDGER_AGENT_TOKEN` | The agent's own token, sent with its pinned name. |
| `SWARM_SECRET` | When the client holds it and no agent token is set, the client derives the token for its own name. The swarm tick derives each spawned agent's token; neither the secret nor the tick's own agent token reaches a spawned agent. |
| `SWARM_ACCESS_CLIENT_ID`, `SWARM_ACCESS_CLIENT_SECRET` | Cloudflare service token for machines off the tailnet; `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET` are read when these are unset. Both parts set, every request that still travels as HTTP — the event stream, a plan artifact fetch and a health probe — carries `CF-Access-Client-Id`, `CF-Access-Client-Secret` and `User-Agent: agentihooks-swarm`, because Cloudflare refuses Python's default user agent with error 1010. |
| `LEDGER_CA_PEM` | The PEM of the CA that signed the ledger's certificate. Set, it is the only CA an https ledger request trusts. |
| `LEDGER_CA_FILE` | Without `LEDGER_CA_PEM`, a CA file trusted beside the system roots. Defaults to `ledger-ca.pem` in the agentihooks home, which `agentihooks init` writes from OpenBao `k8s/agentihooks-swarm-ledger-ca`, field `ca.crt`, when `OPENBAO_URL` and `OPENBAO_TOKEN` are set. |

Every reader of `ledger_link.remote` treats `SWARM_URL`, and `LEDGER_URL` with no `AGENTIHOOKS_DEPLOYMENT`, as a non-local deployment (the full order is in [Client mode resolution](deployment-modes.md#client-mode-resolution)), so a process with it set never accepts page-derived agent tokens. A herdr pane gets its token from the launcher, which exports it after sourcing the operator's env files and unsets `SWARM_SECRET`.

The credential-selection rule below, and the table above, describe what still travels as a real network request: the
event stream (`agentihooks ledger watch`) and a `/healthz` probe. An ordinary ledger read or write, and an upload,
run the ledger API route code in process against the shared database and carry no credential at all; they are
judged by the pinned agent name or by `database_ledger.acting`. The tick's own service writes still need
`AGENTIHOOKS_CONTROLLER_CREDENTIAL`, checked against the hosted ledger's Redis, and a proof ledger's own controls
keep a credential check even running in process, because they issue and exchange a short lived proof credential
rather than trusting the ambient principal.

### Which credential a remote client sends

A remote client picks the first that applies, for the calls that still travel as HTTP:

1. The tick credential `X-Ledger-Tick`, inside a swarm tick that holds the server secret.
2. `X-Controller-Credential` from `AGENTIHOOKS_CONTROLLER_CREDENTIAL`, when the process has no pinned agent.
3. For a pinned agent, `X-Ledger-Token` with `X-Ledger-Agent`. The token is `AGENTIHOOKS_LEDGER_AGENT_TOKEN`; without it, the client derives one from `SWARM_SECRET`; without either, it asks the ledger for a `hive.` token with the hive credential `AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL` that `agentihooks hive add` delivers.

Deriving a credential this way refuses, before any request:

- a process without a pinned agent, which needs both `AGENTIHOOKS_SWARM` and `AGENTIHOOKS_AGENT_NAME`, and with no controller credential: `unauthenticated: a remote ledger client needs a pinned agent identity; the operator credential stays on its host`;
- a pinned agent with no token, no secret and no hive credential: `unauthenticated: a remote ledger client needs AGENTIHOOKS_LEDGER_AGENT_TOKEN or the hive credential AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL from agentihooks hive add`.

A remote read is tried three times, pausing 0.5 and then 1 second, on a connection error or a 5xx answer. A request times out after 10 seconds. A `403` whose body carries `Missing or wrong ledger credential` ends the command with `unauthenticated: the ledger server refused the credential`; a `401` or `403` to the hive token request ends it with `unauthenticated: the ledger server refused the hive credential: <status>`. An unreachable ledger server ends an event-stream watch with `ledger server not answering on <address>`.

### Workstation swarm on the hosted ledger

Put the settings in `~/.agentihooks/.env`, the env file the tick's systemd units load. Values come from your secret store, never from git:

```bash
SWARM_URL=https://swarm.example.com
# the server's secret; the tick derives agent tokens from it
SWARM_SECRET=<server secret from your secret store>
# off the tailnet only
SWARM_ACCESS_CLIENT_ID=<service token id from your secret store>
SWARM_ACCESS_CLIENT_SECRET=<service token secret from your secret store>
```

Then run the swarm as usual. With `SWARM_URL` set:

- `agentihooks ledger` commands, the ledger session hook and the tick's ledger watchdog talk to the hosted ledger and never start, check or restart a local ledger server, whatever `LEDGER_AUTOSTART` says.
- When the tick holds `SWARM_SECRET`, each agent it spawns gets `AGENTIHOOKS_LEDGER_AGENT_TOKEN` derived for its own name and the swarm's slug; without it, the spawned agent gets no token. `SWARM_SECRET` and the tick's own agent token are removed from the spawned agent's environment.
- The herdr launcher sources the operator's env files in the pane, runs `unset SWARM_SECRET`, then exports the agent's token, so a secret in those files never reaches the agent.
- `take-master` asks for `AGENTIHOOKS_HIVE_ID` only when `AGENTIHOOKS_DEPLOYMENT` is not `local`. A workstation that only sets `SWARM_URL` takes the master seat as before.

A single agent outside the tick, such as a session started by hand, needs its own token instead of the secret:

```bash
export SWARM_URL=https://swarm.example.com
export AGENTIHOOKS_SWARM=my-ledger
export AGENTIHOOKS_AGENT_NAME=engineer@abc123-0001
export AGENTIHOOKS_LEDGER_AGENT_TOKEN="$AGENT_TOKEN"     # derived for my-ledger and this name
```

### Check the connection

The health probe carries the same headers as every client request:

```bash
curl -sS https://swarm.example.com/healthz \
  -H "CF-Access-Client-Id: $SWARM_ACCESS_CLIENT_ID" \
  -H "CF-Access-Client-Secret: $SWARM_ACCESS_CLIENT_SECRET" \
  -H "User-Agent: agentihooks-swarm"
```

The health JSON names the ledger folder the server serves; on the hosted service that folder is `/data`. A read through the CLI as an agent proves the token:

```bash
agentihooks api --slug my-ledger --as engineer@abc123-0001 alert list
```

### Limitations

- `SWARM_URL` names one hosted ledger per process. In a session bound to one swarm, a remote call for another swarm's ledger still goes to `SWARM_URL`, even when `LEDGER_URL` is set.
- The service token headers are sent only when both parts are set. One part alone sends neither, so the request reaches Access without a service token.
- The client trusts the system roots for `https`, plus `LEDGER_CA_FILE`, or only `LEDGER_CA_PEM` when that is set. A hive installs `LEDGER_CA_FILE` from its hive endpoint on `hive add` and `hive refresh`; see
  [Ledger CA on a hive](../pillars/hives.md#ledger-ca-on-a-hive).

### Client troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `a remote ledger client needs SWARM_URL, the address of the hosted ledger server` | The process is remote through `AGENTIHOOKS_DEPLOYMENT`, but has neither `SWARM_URL` nor `LEDGER_URL` | Set `SWARM_URL` |
| A local ledger server still starts on the workstation | `SWARM_URL` is missing from the environment the hook or tick runs in, or the session is bound to another swarm | Put `SWARM_URL` in `~/.agentihooks/.env`; check `AGENTIHOOKS_SWARM` names the hosted ledger's slug |
| `unauthenticated: a remote ledger client needs a pinned agent identity` | No `AGENTIHOOKS_AGENT_NAME`, or no `AGENTIHOOKS_SWARM` (a pinned agent needs both), and no controller credential | Run as a named agent, or give the tick `AGENTIHOOKS_CONTROLLER_CREDENTIAL` |
| `unauthenticated: a remote ledger client needs AGENTIHOOKS_LEDGER_AGENT_TOKEN or the hive credential` | A named agent with no token, no `SWARM_SECRET` and no hive credential delivered | Set `AGENTIHOOKS_LEDGER_AGENT_TOKEN`, or run the agent from the tick |
| `unauthenticated: the ledger server refused the credential` | The token was derived for another slug or name, or from another secret | Derive it again for the exact slug and agent name from the server's current secret |
| `unauthenticated: the ledger server refused the hive credential: <status>` | The hive credential from `agentihooks hive add` is wrong or no longer known to the ledger | Run `agentihooks hive add` again from the UI hive, or set `AGENTIHOOKS_LEDGER_AGENT_TOKEN` |
| A spawned agent has no `SWARM_SECRET` | Intended: the tick and the launcher remove it | Nothing to fix; the agent uses its own `AGENTIHOOKS_LEDGER_AGENT_TOKEN` |

## Relayed operator words

A master posts a decision the operator gave it in its own pane with `agentihooks api relay`. The ledger stores
it as the operator's entry only when the quote is the operator's own words, recorded by the hooks. A hosted ledger
server holds no record of what the operator typed on the workstation, so it reads those words from the shared swarm
Redis, where the workstation hooks mirror them.

### What is recorded

- Every prompt the operator types in a named session (`UserPromptSubmit`) and every `AskUserQuestion` answer,
  with its notes, is appended to the operator words store, `~/.agentihooks/operator_words/words.sqlite3`. Prompts
  the swarm puts into a pane (inbox wakes, idle nudges, marked deliveries, task notifications, channel items) are
  never recorded, and neither is the launch or handoff prompt of an agent the tick started.
- An entry recorded for a swarm is also mirrored into the swarm Redis. Each speaker's name joins the set
  `agentihooks:swarm:operator-words`, and the entry lands in the sorted set
  `agentihooks:swarm:operator-words:<name>:entries`, scored by its time, as `{"swarm", "at", "words"}`.
- An entry the mirror could not write, because Redis was unreachable or refused the write, stays marked unpublished
  and is written the next time the store is opened, oldest first. Entries recorded before the mirror existed are
  published the same way.
- What the operator types or answers himself in a named session with no swarm is shared too, the newest 1000 such
  entries of a session name. Readers know his words from it, but such an entry backs no quote on another machine. The
  prompt an agent was launched with, a headless run, a crew seat of a quick swarm and entries kept before this rule
  stay on the workstation only. Codex and Copilot do not show their launch prompt, so there the first prompt of each
  session stays local too.
- A session outside a swarm has no bus settings of its own, so its hook writes with the saved ones of the root hive,
  `~/.agentihooks/root-bus/bus.env`. On a machine without that file its words wait in the local store and are not
  marked as published.
- A credential the secret patterns find is written to the shared store as `[REDACTED:<pattern>]`.
- When the bin removes a ledger for good, that swarm's words are removed from the local store and from Redis.

### What the server checks

The server lands a relay only when every check passes. A failed check refuses the relay and names it:

| Check | Refusal |
|---|---|
| The item exists | `relay on <item> refused: the entry does not exist` |
| The relaying agent is an orchestrator of the ledger, its master | `relay on <item> refused: <name> is not an orchestrator of this ledger` |
| The quote has at least three words, and those words, in order and ignoring case and spacing, sit inside one recorded entry, in words the operator typed outside a pasted block | `relay on <item> refused: the server could not verify at least three quoted operator words in its recorded prompts or answers` |

The quote is searched in the entries of the relaying agent's own names and of every master and planner of its swarm
that has recorded words. A Doctor master also searches the masters of the swarm it watches. Engineer and CI sessions
never count, and neither do words from another swarm's sessions. A relay matches words of any age.
`agentihooks doctor <slug> start` and `stop` run the same check for the watched master's `--quote` and accept only
words recorded in the last thirty minutes; see [Master orders for its Doctor](../pillars/swarm.md#master-orders-for-its-doctor).

The server reads its own store first, then the mirrored entries in Redis, newest first. A quote the hooks never
recorded is refused on both. The stored entry carries `by: operator`, `relayed_by` (the master),
`relayed_from: master pane` and `quote`, the matched span as the operator wrote it. A question takes the relay as an
answer; any other item takes it as a comment.

The `agentihooks api relay` command runs the same check on the master's machine before it sends, and stops with
`relay refused: the quote is not in an operator prompt or answer any master or planner of this swarm recorded`
when it fails there.

### Relay configuration

The workstation hooks and the hosted server must resolve the same Redis. Both use the swarm Redis client:

| Variable | Used when | Meaning |
|---|---|---|
| `AGENTIHOOKS_HIVE_REDIS_URL` | The process is not in local mode (`AGENTIHOOKS_DEPLOYMENT` is set to a mode other than `local`, or it is unset and `LEDGER_URL` is set) | The Redis the hosted swarm shares |
| `AGENTIHOOKS_SWARM_REDIS_URL` | Otherwise | The swarm Redis; default `redis://127.0.0.1:6379/0` |
| `AGENTIHOOKS_SWARM_KEY_PREFIX` | Always | Root of every swarm key; default `agentihooks` |

The Redis URL carries the credential that authenticates the read and the write. Keep it in `~/.agentihooks/.env` or
the server's secret, never in code or a committed file.

### Relay usage

Relay a decision the operator typed in the master pane, quoting at least three of his words:

```bash
agentihooks ledger \
  --slug example-swarm \
  --as master@a1b2c3-0001 \
  relay tasks/t747 \
  "Scale the stable hive to eight agents." \
  --quote "scale the stable hive"
```

A landed relay prints `{"relayed": true, "item": "tasks/t747"}`. Queued for replay while the server is unreachable,
it prints `"relayed": false` with `"queued": true`.

### Relay limitations

- The hosted server sees only words the workstation mirrored. While the workstation cannot reach Redis, its new
  words stay local, and relays of them are refused on the hosted ledger until a later store open publishes them.
- A master's relay check uses the master's own store and Redis, so it can pass on the workstation and still be
  refused by a server that reads a different Redis.
- Words recorded before a session was bound to a swarm carry no swarm and are never mirrored.

### Relay troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `relay refused: the quote is not in an operator prompt or answer …` from the command | The quote is under three words, the operator never typed it in a master or planner pane of this swarm, or it spans two separate prompts | Quote at least three consecutive words from one prompt or answer the operator gave in that pane |
| The command passes, then the server refuses with `could not verify at least three quoted operator words` | The workstation and the server resolve different Redis URLs, the mirror has not published the words yet, or the key prefix differs | Compare the Redis URL and `AGENTIHOOKS_SWARM_KEY_PREFIX` on both sides |
| `is not an orchestrator of this ledger` | The relaying session joined the ledger as a member, or is not the master | Relay from the master session, which joins as orchestrator |
| The server knows no words of a master that has recorded words | The words carry no swarm, or Redis refused the write | Check `AGENTIHOOKS_SWARM` in that session and the Redis user's write permission on `agentihooks:swarm:operator-words*` |

## Evidence

- `tests/swarm_ledger/test_swarm_url_client.py` covers the client: `SWARM_URL` makes the client remote and sets its base address, a remote client without an address names `SWARM_URL`, the access headers need both parts and ride every API request, ledger transport request, upload, proof ledger call, proof control call and health probe, a pinned agent derives its token from the server secret, and `SWARM_URL` never starts a local server. `tests/swarm/test_runtime.py` checks that a spawned agent gets its own token and never the server secret; `tests/swarm/test_ledger_watchdog.py` that the watchdog leaves a remote ledger alone.
- `tests/swarm_ledger/test_edge_auth.py` covers the authority. It refuses a forged assertion, a wrong audience, a wrong issuer, an expired assertion, one without an expiry, an HS256 assertion, a failed certs read, the page credential and a wrong or foreign agent token. It accepts a valid assertion and a server secret agent token.
- `tests/swarm_ledger/test_edge_auth_server.py` runs the real ledger server in edge mode:
  - the v1 API serves an Access operator and a server secret agent;
  - the page server takes an operator write behind Access;
  - both refuse the page credential.
- `tests/swarm_ledger/test_authority_context.py` covers the tick credential: it accepts a current `X-Ledger-Tick` and refuses one for another ledger, an expired one, one past the 900 second window, a tampered or malformed one, and any tick credential when the server has no `SWARM_SECRET`.
- `tests/context/test_operator_words.py` covers the mirror: swarm words reach a server without the local store while words with no swarm stay local, the newest shared words win, removing a swarm drops only its shared words, an unreachable or failing Redis keeps the local words, and the shared client connects once per process and retries after a refusal. `tests/swarm_ledger/test_ledger_relay.py` runs a hosted ledger that lands a relay of words recorded on the workstation and refuses an unrecorded quote and an engineer's words.
