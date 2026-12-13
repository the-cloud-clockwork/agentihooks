---
title: Instructions register engine
parent: Reference
nav_order: 54
---

# Instructions register engine

The engine keeps instructions current within a namespace. It embeds each new
instruction, retrieves nearby vectors from Redis, reranks them and asks a judge
which older instructions it supersedes. It removes only the selected source
references before storing the new vector. The core interfaces are `Register`,
`Source`, `Embedder`, `Reranker`, `Judge` and `VectorStore` in
`scripts.instruction_register`.

## Connect an instruction source

A process supplies a `Source` with `entries(namespace)` and
`remove(namespace, instruction)`. The engine passes the instruction the judge
saw, with its reference and text. Removal returns true when it removed the entry
or the reference is already absent, so interrupted registrations can retry. It
returns false and keeps the entry when the entry's text changed after the judge
saw it; the engine then leaves that reference and its vector in place and
reports it under `kept`. Any answer other than true or false is a source failure
and leaves the reference pending. A factory takes no arguments and returns that
source. The command loads it with `--source module:factory`. The module must be
importable by the agentihooks interpreter, which is the uv tool environment of
the installed command, not the caller's: put its folder on `PYTHONPATH` or
install it into that environment. An import failure names the module; any other
loading problem reports the expected `module:factory` shape.

The caller persists the new instruction's text and reference in its authoritative
source before calling register. The engine owns vector indexing and supersession;
the process owns instruction storage. Use the same namespace and source for
registration, search and reindexing.

```bash
agentihooks instructions register \
  --namespace team-rules \
  --source my_app.instructions:source \
  --ref rule-42 \
  --text "Use the new deployment procedure."

agentihooks instructions search \
  --namespace team-rules \
  --source my_app.instructions:source \
  --text "deployment procedure" \
  --limit 10

agentihooks instructions reindex \
  --namespace team-rules \
  --source my_app.instructions:source
```

Registration prints a JSON outcome with `instruction`, `removed`, `pending`,
`stored`, `reason` and `kept`, the judged entries a source refused to remove,
with the text their vectors still hold. Incomplete storage, pending removals or
a nonempty reason returns exit code one; a refusal alone does not. A retry reads
the saved checkpoint before embedding, so it completes while the embedder is
down. A selection failure for new text at a reference clears that reference's
older checkpoint first, so the next registration of any text selects again.
Search prints ordered candidates without changing the
source. Reindex reads the stored references before the source, so an instruction
another writer stores and indexes meanwhile keeps its vector; it drops stored
vectors whose reference is no longer in the source, clears a reference's
checkpoint when the checkpointed text differs from the text it indexes, prints an
outcome for each source instruction and returns one when any outcome is
incomplete.

Failure reasons report a safe operation stage. Provider and source exception
details are excluded from command output.

## Configure gateway and Redis

Set `REDIS_URL` to the Redis database used by the source process; the command
names it when it is missing. Keep its credentials and the gateway key in
environment variables. The command constructs its Redis client at invocation
time with socket and connect timeouts from `REDIS_SOCKET_TIMEOUT`, five seconds
by default. Each adapter reads these settings on every
call:

| Variable | Default | Purpose |
|:--|:--|:--|
| `AGENTIHOOKS_INSTRUCTION_REGISTER_URL` | Built in gateway | Base URL, with an optional API prefix such as `https://gateway.example.com/v1` |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_KEY` | Empty | Gateway bearer key; workstation sessions get it from OpenBao at launch |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_MODEL` | `instruction-register-embedding` | Embedding model route |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_DIMENSION` | `256` | Expected vector dimension |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_RERANK_MODEL` | `instruction-register-rerank` | Chat model route for relevance scoring |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_JUDGE_MODEL` | `instruction-register-judge` | Chat model route |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_RELEVANCE_FLOOR` | `0.5` | Lowest reranker score a candidate needs to reach the judge |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_SIMILARITY_FLOOR` | `0.7` | Lowest cosine to the new instruction a stored one needs to reach the reranker and the judge |

The URL accepts HTTPS, loopback HTTP for tests, or HTTP for cluster Service hosts
ending in `.svc` or `.svc.cluster.local`. For example, the cluster gateway can use
`http://gateway.namespace.svc:4000/v1`. Other HTTP hosts are refused. Service hosts
require valid ASCII DNS labels and ports. URLs containing credentials, queries or
fragments are refused. Service HTTP also rejects control characters. Requests have
a thirty second timeout and a two mebibyte response limit. Redirects are refused.
Requests to the built in gateway host, with any path, also carry `CF-Access-Client-Id` and `CF-Access-Client-Secret` from
`SWARM_ACCESS_CLIENT_ID` and `SWARM_ACCESS_CLIENT_SECRET` when both are set, so a
workstation passes the Cloudflare Access application in front of it. Requests to
any other host, and plain HTTP, carry neither.

Workstation sessions receive the key and the Access service token by reference:
every launcher `init-agent` writes and the shell block `agentihooks init` writes
evaluate the OpenBao export described in
[Hosted ledger auth](hosted-ledger-auth.md#workstation-agent), which reads the key
from record `k8s/gateway-tools` field `LITELLM_KEY`, the reference the cluster's
ExternalSecret uses. A key already in the environment is kept.
Culture set, the swarm reindex command and `agentihooks instructions reindex`
embed through one embedder per command: after its first failure other than an
explicit content refusal, every later embedding fails at once without a request,
so a gateway that hangs costs one timeout. An explicit content refusal is
reported for its line while later lines still register. Culture add and swarm
learned first index older lines that have no vector yet with a backfill embedder
of their own, which stops the backfill after its first failure other than an
explicit content refusal; the new line registers through a separate embedder and still
gets one attempt, so they cost at most two timeouts and a line the model refuses
never stops a later line from registering. Every one of these commands still
writes its culture text and notes, and culture set and reindex list each line
they could not register.
When a line fails, swarm learned adds a `failed` list to its output and culture
add prints a JSON report with a `failed` list on standard error beside the
retained culture; each item names a line that was not indexed or whose
selection failed.
A reply nested too deeply to decode makes the reranker and the judge answer
empty, so the new instruction is stored and nothing is removed.
The shared memory and ledger knowledge embedding URL checks stay unchanged.

The embedding adapter reuses `hooks.memory.embedding_process.Provider`. Responses
must have the configured dimension and identify the requested model. For the
default route, `openai/text-embedding-3-small` and
`openrouter/openai/text-embedding-3-small` are also accepted as its upstream
identity. The provider's optional `response_models` tuple defaults to empty, so
other callers retain strict name checking. The route supplies any dimension
reduction; the adapter sends `model` and `input`. Reindex a namespace after changing
the embedding model or dimension.

A registration shows the reranker and the judge only the stored instructions
whose own cosine to the new one meets the similarity floor, so an instruction
under it is never retired, whatever the models answer. Search applies no floor.
`python -m scripts.swarm.learned_restore SLUG` lists the seat notes that were
retired as superseded while under the floor against their successor, and with
`--apply` restores them; only the operator or the master of the swarm runs it.
It restores canon first, then insight, then the newest notes, for as many notes
below canon as the seat's learned cap has room; a note that finds no room stays
retired with the reason `wrongly superseded, not restored, seat at cap`, and a
later run restores it once the seat has room. A note it cannot write is named
on standard error, an embedding failure is named there with the number of texts
it cost, and the run goes on to print its counts.

The reranker calls chat completions with the new instruction and indexed
candidate texts, and asks for one score per candidate. Its scoring response is a
JSON object whose only key `scores` holds rows of integer `index` and numeric
`relevance_score`. The adapter orders scores from highest to lowest and returns
at most ten candidates. A candidate the response leaves unscored, or whose row
carries no `relevance_score` or a null one, is left out, so it counts as below the
relevance floor and is kept while the other rows still rank. Invalid, duplicate or out of
range indices and non numeric scores are refused.

The judge receives the new instruction and indexed candidate texts as data and
asks for one verdict per candidate. It returns one JSON object whose only key
`verdicts` holds rows of integer `index` and `verdict`, either `replace` or
`keep`. A candidate is removed only when exactly one row names its index with
`replace`. A candidate with no row, an unknown verdict or a repeated index is
kept. A row that is not an object, or whose index is not an integer naming a
candidate, removes nothing at all, nor do malformed JSON or a judge timeout.
An embedding failure stores no vector. A rerank failure preserves old instructions
and the engine reports the selection failure alongside the stored new vector.

See [CLI commands](cli-commands.md#agentihooks-instructions) and
[configuration](configuration.md#instructions-register-engine).
