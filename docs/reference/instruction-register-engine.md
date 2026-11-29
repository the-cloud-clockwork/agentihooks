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
saw it; the engine then leaves that reference and its vector in place. A factory
takes no arguments and returns that source. The command loads it with
`--source module:factory`.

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
`stored` and `reason`. Incomplete storage, pending removals or a nonempty reason
returns exit code one. Search prints ordered candidates without changing the
source. Reindex prints an outcome for each source instruction and returns one
when any outcome is incomplete.

Failure reasons report a safe operation stage. Provider and source exception
details are excluded from command output.

## Configure gateway and Redis

Set `REDIS_URL` to the Redis database used by the source process. Keep its
credentials and the gateway key in environment variables. The command constructs
its Redis client at invocation time. Each adapter reads these settings on every
call:

| Variable | Default | Purpose |
|:--|:--|:--|
| `AGENTIHOOKS_INSTRUCTION_REGISTER_URL` | Built in gateway | Base URL, with an optional API prefix such as `https://gateway.example.com/v1` |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_KEY` | Empty | Gateway bearer key |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_MODEL` | `instruction-register-embedding` | Embedding model route |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_DIMENSION` | `256` | Expected vector dimension |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_RERANK_MODEL` | `instruction-register-rerank` | Chat model route for relevance scoring |
| `AGENTIHOOKS_INSTRUCTION_REGISTER_JUDGE_MODEL` | `instruction-register-judge` | Chat model route |

The URL accepts HTTPS, loopback HTTP for tests, or HTTP for cluster Service hosts
ending in `.svc` or `.svc.cluster.local`. For example, the cluster gateway can use
`http://gateway.namespace.svc:4000/v1`. Other HTTP hosts are refused. Service hosts
require valid ASCII DNS labels and ports. URLs containing credentials, queries or
fragments are refused. Service HTTP also rejects control characters. Requests have
a thirty second timeout and a two mebibyte response limit. Redirects are refused.
The shared memory and ledger knowledge embedding URL checks stay unchanged.

The embedding adapter reuses `hooks.memory.embedding_process.Provider`. Responses
must have the configured dimension and identify the requested model. For the
default route, `openai/text-embedding-3-small` and
`openrouter/openai/text-embedding-3-small` are also accepted as its upstream
identity. The provider's optional `response_models` tuple defaults to empty, so
other callers retain strict name checking. The route supplies any dimension
reduction; the adapter sends `model` and `input`. Reindex a namespace after changing
the embedding model or dimension.

The reranker calls chat completions with the new instruction, indexed candidate
texts and the requested limit. Its scoring response is a JSON object with
`results` containing integer `index` and numeric `relevance_score` fields. The
adapter orders scores from highest to lowest and returns at most ten candidates.
Invalid, duplicate or out of range indices are refused.

The judge receives the new instruction and indexed candidate texts as data. It
returns one JSON object: `{"superseded": [0, 2]}`. Indices refer only to those
candidates. Malformed JSON, invalid indices or a judge timeout removes nothing.
An embedding failure stores no vector. A rerank failure preserves old instructions
and the engine reports the selection failure alongside the stored new vector.

See [CLI commands](cli-commands.md#agentihooks-instructions) and
[configuration](configuration.md#instructions-register-engine).
