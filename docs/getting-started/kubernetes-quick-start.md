---
title: Kubernetes Quick Start
nav_order: 6
parent: Getting Started
permalink: /docs/getting-started/kubernetes-quick-start/
---

# Kubernetes Quick Start

Install the swarm hub on a Kubernetes cluster with the `agentihooks-swarm` Helm chart: the ledger, the controller, the event hub and a bundled NATS server with JetStream, which also keeps the swarm's keys. The chart starts no Redis. Every release publishes the chart as an OCI artifact on ghcr beside the images, with the chart version equal to the release version. Agents run on hives that join afterwards; see [Add a hive](add-hive-quick-start.md).

## Prerequisites

- A Kubernetes cluster and a `kubectl` context with rights to create a namespace, Deployments, StatefulSets, Services and Secrets.
- Helm 3.8 or later, which pulls OCI charts.
- A storage class for the ledger and JetStream volumes.
- A namespace for the release:

  ```bash
  kubectl create namespace agentihooks
  ```

## Install the hub

Write `values.yaml`:

```yaml
image:
  tag: release

hub:
  enabled: true

nats:
  enabled: true
  config:
    jetstream:
      enabled: true
```

Install it, naming the release tag you want without its `v` prefix, such as `2.4.1` for `v2.4.1`:

```bash
helm upgrade --install agentihooks-swarm \
  oci://ghcr.io/the-cloud-clockwork/charts/agentihooks-swarm \
  --version <version> --namespace agentihooks -f values.yaml
```

The repository's `deploy/helm/agentihooks-swarm/examples/` folder holds the same hub values as `hub.yaml`, a hub on a NATS outside the release as `external-nats.yaml`, and a worker hive with no hub as `hive-only.yaml`.

### Use an existing NATS

To run the hub on a NATS server you already operate, turn the bundled one off and point the hub bus at yours:

```yaml
hub:
  enabled: true
  bus:
    url: nats://nats.nats.svc.cluster.local:4222

nats:
  enabled: false
```

The server needs JetStream enabled with file storage: it holds the hub's durable consumers and the swarm's keys. The first process creates the two record buckets, so its login must be allowed to. A server that signs its users takes its credential from a Secret: name it once in `controller.secretEnv` as `AGENTIHOOKS_BUS_CREDENTIALS`, and the controller, hub, ledger, API and join service all get it by reference, except a part that names an address of its own and a join service with `hive.join.natsSigner`, which signs its own. An address with a login in it goes into a Secret the same way, as `AGENTIHOOKS_BUS_URL`; typed into the values it is refused, since every pod spec would show it. A part that needs a login of its own names it in its own `secretEnv`, such as `hub.secretEnv`.

### Move a release off its Redis

The chart keeps the swarm's keys in NATS records and takes no Redis. A release that still names one is refused, by `helm upgrade` and by Argo CD: through `redis.*`, `hive.join.memberRedisUrl`, `hive.join.redisSecret`, `stateBusCutover.enabled`, an `AGENTIHOOKS_SWARM_STORE` other than `records`, or `REDIS_URL`, `AGENTIHOOKS_SWARM_REDIS_URL` or `AGENTIHOOKS_HIVE_REDIS_URL` in any environment list. Settings that name none, such as `redis.enabled: false`, still render. The render cannot read Secrets, so take those names out of the Secrets that `envFromSecrets` and `secretEnv` load yourself. `helm upgrade` also refuses while the StatefulSet of the Redis an older chart started exists. Argo CD renders without reading the cluster and cannot see that StatefulSet, so do this before you sync. A sync that came first stops at the start instead, see [The controller stops beside the old volume](#the-controller-stops-beside-the-old-volume).

Move the keys with release 2.17.1581 first, the last one that carries the move command. The commands assume the release name `agentihooks-swarm` and that the old release already ran the bundled NATS.

1. Stop everything that writes to the swarm, joined hives included, and leave Redis and NATS running:

   ```bash
   kubectl -n agentihooks scale statefulset/agentihooks-swarm-ledger deployment/agentihooks-swarm-controller deployment/agentihooks-swarm-hub --replicas=0
   ```

   Scale the API and the workers to zero too when your values turn them on.

2. Open a shell in the namespace on the image of release 2.17.1581, with both addresses set. The label lets it through the chart's network policy. For a Redis you run yourself, leave its `--env` out and type the address in that shell with `read -rs AGENTIHOOKS_SWARM_REDIS_URL && export AGENTIHOOKS_SWARM_REDIS_URL`, so its credential reaches no history:

   ```bash
   kubectl -n agentihooks run records-move --rm -it --restart=Never \
     --image=ghcr.io/the-cloud-clockwork/agentihooks-swarm:2.17.1581 \
     --labels=app.kubernetes.io/name=agentihooks-swarm,app.kubernetes.io/instance=agentihooks-swarm \
     --env=AGENTIHOOKS_SWARM_REDIS_URL=redis://agentihooks-swarm-redis:6379/0 \
     --env=AGENTIHOOKS_BUS=nats --env=AGENTIHOOKS_BUS_URL=nats://agentihooks-swarm-nats:4222 \
     --command -- bash
   ```

3. In that shell create the two record buckets, move the keys and count both sides. `--replicas` is the number of NATS servers that keep a copy, 1 for the bundled one:

   ```bash
   python -m scripts.inbox.records_move provision --replicas 1
   python -m scripts.inbox.records_move to-nats --apply
   python -m scripts.inbox.records_move count
   ```

   The move reads every key back and compares it before it opens the store in NATS. When a key differs or changed meanwhile it says so, leaves the keys in Redis and can be run again. Go on only when `count` prints `"the keys are in": "records"`.

4. Take every setting that names a Redis out of the values. If the chart started the Redis, delete its StatefulSet, which keeps its volume. Then upgrade:

   ```bash
   kubectl -n agentihooks delete statefulset agentihooks-swarm-redis
   ```

Keep the volume claim `data-agentihooks-swarm-redis-0` until the swarm has run on NATS for as long as you want a way back. An install whose keys are moved starts beside it.

### The controller stops beside the old volume

Only the first start step of the controller, its `wait` container, opens a fresh store. Before it does, it asks the Kubernetes API whether the volume claim `data-<fullname>-redis-0` of an older chart's Redis exists. If it does, the step stops, opens nothing and names this page; the other services find no open store until then. The claim is only read, never changed.

```bash
kubectl -n agentihooks logs deployment/agentihooks-swarm-controller -c wait
```

- To keep the old keys, set the chart version back to 2.17.1581 and sync. That chart starts the Redis again on the volume it had. Then follow the steps above and sync the newer chart.
- To start without them, set `controller.oldVolumeCheck: false`. The volume stays where it is. The same goes for a new install under the name of a removed one, since removing a release keeps that claim.

The question needs a Role that may read that one claim, which the chart creates, and a way from the pod to the Kubernetes API. When the API gives no clear answer the step says on every try that it cannot tell, and after four minutes its container ends and is started again. `controller.oldVolumeCheck: false` skips the question and the Role. With a store named in `controller.env` nothing is asked, since such an install never opens a fresh store.

### Bring old keys into a store that is already in use

Releases 2.17.1583 to 2.17.1585 opened an empty store without a word when Argo CD synced them before the keys were moved. Such an install runs, but the swarms it had are missing, and the old Redis volume still holds them. A newer release finds the store open and starts too, so nothing warns you. The move command refuses such a store, since a move replaces everything in it:

```text
the keys are not on redis, where a move to records starts
```

Two commands show whether an install is in this state. It is when the first one finds the volume claim and the second one prints `never moved`:

```bash
kubectl -n agentihooks get pvc data-agentihooks-swarm-redis-0
kubectl -n agentihooks exec statefulset/agentihooks-swarm-ledger -- python -c \
  'from scripts.inbox.record_client import open_records; print("moved" if open_records().get("_rights").value else "never moved")'
```

The steps below add the old keys and keep what was written since. Do not get past the refusal in another way: the move command deletes every key that only the new store holds.

1. Turn off automated sync of the Argo CD Application, or it starts the services again. Then stop everything that writes to the swarm, joined hives included, and leave NATS running. Scale the API and the workers to zero too when your values turn them on:

   ```bash
   kubectl -n agentihooks scale statefulset/agentihooks-swarm-ledger deployment/agentihooks-swarm-controller deployment/agentihooks-swarm-hub --replicas=0
   kubectl -n agentihooks wait pod -l 'app.kubernetes.io/instance=agentihooks-swarm,app.kubernetes.io/component in (ledger,controller,hub)' --for=delete --timeout=6m
   ```

2. Start one pod with a Redis on a copy of the old volume, which is mounted for reading only, and the image of release 2.17.1581 beside it. The labels let it through the chart's network policy. When your older values named another Redis image, use that one. For a NATS of your own change the address. One that signs its users also needs an entry in `env` such as `{name: AGENTIHOOKS_BUS_CREDENTIALS, valueFrom: {secretKeyRef: {name: <secret>, key: <key>}}}`:

   ```bash
   kubectl -n agentihooks apply -f - <<'POD'
   apiVersion: v1
   kind: Pod
   metadata:
     name: old-keys
     labels: {app.kubernetes.io/name: agentihooks-swarm, app.kubernetes.io/instance: agentihooks-swarm}
   spec:
     restartPolicy: Never
     securityContext: {fsGroup: 999}
     initContainers:
       - name: copy
         image: redis:7-alpine
         command: [sh, -c, "cd /old; for f in appendonlydir *.aof *.rdb; do [ ! -e $f ] || cp -R $f /data/ || exit 1; done"]
         securityContext: {runAsUser: 999, runAsGroup: 999}
         volumeMounts: [{name: old, mountPath: /old, readOnly: true}, {name: data, mountPath: /data}]
     containers:
       - name: redis
         image: redis:7-alpine
         args: [redis-server, --appendonly, "yes", --bind, 127.0.0.1]
         securityContext: {runAsUser: 999, runAsGroup: 999}
         volumeMounts: [{name: data, mountPath: /data}]
       - name: move
         image: ghcr.io/the-cloud-clockwork/agentihooks-swarm:2.17.1581
         command: [sleep, infinity]
         env:
           - {name: AGENTIHOOKS_SWARM_REDIS_URL, value: "redis://127.0.0.1:6379/0"}
           - {name: AGENTIHOOKS_BUS, value: nats}
           - {name: AGENTIHOOKS_BUS_URL, value: "nats://agentihooks-swarm-nats:4222"}
     volumes:
       - name: old
         persistentVolumeClaim: {claimName: data-agentihooks-swarm-redis-0}
       - name: data
         emptyDir: {}
   POD
   kubectl -n agentihooks wait pod/old-keys --for=condition=Ready --timeout=5m
   ```

3. Save this script. It runs on the move command's own code. While it works it holds the store, so a process you forgot to stop is refused:

   ```bash
   cat > bring-old-keys.py <<'SCRIPT'
   import itertools
   import json
   import re
   import sys
   import time
   from dataclasses import replace

   from scripts.inbox import records_move as move
   from scripts.swarm.store import redis_client

   OPEN, HELD = b"records", b"held records bring-old-keys"
   COUNTER = re.compile(r":(revision|published|generation)$|:sequence:")


   def joined(key, old, new):
       if new is None:
           return old
       if old.kind != new.kind:
           return new
       if new.kind in ("hash", "zset"):
           return replace(new, value={**old.value, **new.value})
       if new.kind == "set":
           return replace(new, value=sorted({*old.value, *new.value}))
       if new.kind == "string" and COUNTER.search(key):
           return replace(new, value=max(old.value, new.value, key=int))
       return new


   def marks(page):
       return {key: value.mark() for key, value in page.items()}


   def bring(old, new):
       in_store, left = new.keys(), []
       for keys in itertools.batched(sorted(old.keys()), move.PAGE):
           old_page = move.read_page(old.redis, keys)
           on_both = [key for key in old_page if key in in_store]
           new_page = move.read_page(new.redis, on_both) if on_both else {}
           result = {key: joined(key, value, new_page.get(key)) for key, value in old_page.items()}
           changed = {key: value for key, value in result.items() if value != new_page.get(key)}
           left += [key for key in on_both if key not in changed and result[key].value != old_page[key].value]
           if changed:
               new.write(changed)
               if wrong := move._differ(marks(changed), marks(move.read_page(new.redis, changed)), new.now_ms()):
                   raise move.MoveError(f"{len(wrong)} keys of the store differ from what was written")
       return left


   redis, records = redis_client(), move.open_records()
   old, new = move.Side(redis, records, "redis"), move.Side(redis, records, "records")
   gate = records.get("_gate").value
   if gate not in (OPEN, HELD) or records.get("_rights").value:
       sys.exit("nothing to bring over: the store is not open, or its keys were moved already")
   old_keys, new_keys = old.keys(), new.keys()
   counts = {"old keys": len(old_keys), "keys in the store": len(new_keys), "on both": len(old_keys & new_keys)}
   print(json.dumps(counts))
   if "--apply" in sys.argv:
       move._turn(records, gate, HELD)
       try:
           time.sleep(move.SETTLE_S)
           left = bring(old, new)
           move._stop_writes(redis, records, HELD)
       finally:
           move._turn(records, HELD, OPEN)
       print(json.dumps({"keys in the store now": len(new.keys()), "left as they were": left}))
   SCRIPT
   ```

4. Run it once to count, then with `--apply`, which takes about a minute:

   ```bash
   kubectl -n agentihooks exec -i old-keys -c move -- python - < bring-old-keys.py
   kubectl -n agentihooks exec -i old-keys -c move -- python - --apply < bring-old-keys.py
   ```

   A key only the old Redis holds is added with the time it ends. Where both sides hold a set, a hash or a sorted set, the members the store lacks are added. Any other key both hold keeps the value written since, and its name is printed when the old value differs; a counter keeps the higher number. A key or a member deleted since comes back, such as a hive you removed: remove it again afterwards. Every key is read back and compared. When the script stops with an error, the store keeps all it had: run it again before you go on.

5. Remove the pod, start the services again and turn automated sync back on. The counts are the defaults of the chart; use yours when your values set others:

   ```bash
   kubectl -n agentihooks delete pod old-keys
   kubectl -n agentihooks scale deployment/agentihooks-swarm-hub --replicas=2
   kubectl -n agentihooks scale statefulset/agentihooks-swarm-ledger deployment/agentihooks-swarm-controller --replicas=1
   ```

The second command from above now prints `moved`, and the script does nothing when it is run again. The old volume claim stays where it is.

## Verify

```bash
kubectl rollout status statefulset/agentihooks-swarm-ledger -n agentihooks
kubectl rollout status deployment/agentihooks-swarm-controller -n agentihooks
kubectl rollout status deployment/agentihooks-swarm-hub -n agentihooks
helm test agentihooks-swarm --namespace agentihooks
```

Each rollout reports `successfully rolled out` and `helm test` runs the ledger health pod to `Succeeded`. A hub pod counts as ready only once it has subscribed to slot requests from hives, so the hub rollout finishes after both replicas serve; see [Hub readiness and rollouts](../reference/deployment-modes.md#hub-readiness-and-rollouts). Reach the ledger page locally:

```bash
kubectl -n agentihooks port-forward service/agentihooks-swarm-ledger 8765:8765
```

Then open `http://127.0.0.1:8765/`. Publish the ledger outside the cluster with the chart's `ingress` values or your own route.

## Host names the ledger answers

The ledger refuses every request whose `Host` header it does not list with `403 forbidden` and the message `Host not allowed`. The chart builds that list into `SWARM_ALLOWED_HOSTS` on the ledger StatefulSet from:

| Source | Names added |
|---|---|
| The ledger Service | `<fullname>-ledger:<port>`, `<fullname>-ledger.<namespace>:<port>`, `<fullname>-ledger.<namespace>.svc:<port>` and `<fullname>-ledger.<namespace>.svc.cluster.local:<port>` |
| `ingress.host` | That host, when `ingress.enabled` is true |
| `ledger.publicUrl` | Its host and port, through `SWARM_PUBLIC_URL`; empty, the chart uses `https://<ingress.host>` with the ingress on and the Service address without it |
| `ledger.allowedHosts` | Each entry as written; empty by default |

List every other address clients dial in `ledger.allowedHosts`. The common case is a `ledger.publicUrl` set to a public route while hives still reach the ledger at an internal address: without that address in the list, every hive agent is refused on every read and write, while clients on the public route keep working.

```yaml
ledger:
  publicUrl: https://swarm.example.com
  allowedHosts:
    - swarm-ledger.example.internal:8765
```

Each entry must equal the `Host` header the client sends: the host name, and the port whenever the client's URL carries one. Each entry is also accepted as a browser origin over `http` and `https`. Check the rendered value before you upgrade:

```bash
helm template agentihooks-swarm oci://ghcr.io/the-cloud-clockwork/charts/agentihooks-swarm \
  --version <version> -f values.yaml --show-only templates/ledger.yaml | grep -A1 SWARM_ALLOWED_HOSTS
```

## Enroll workers

The hub runs no agents. Each machine or worker pod that runs agents joins as a hive with one invite: issue it with `agentihooks hive invite`, then join a machine with `agentihooks hive join` or install a hive only release of this chart. Follow [Add a hive](add-hive-quick-start.md).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `helm upgrade` cannot pull the chart | Check the version exists on the release page; Helm older than 3.8 cannot pull OCI charts |
| Pods stay `Pending` | `kubectl -n agentihooks describe pod <pod>`; a missing storage class or node capacity holds the volumes or the pods |
| The ledger or controller cannot reach the swarm's store | `kubectl -n agentihooks logs statefulset/agentihooks-swarm-ledger`; check the NATS pod is ready, or `hub.bus.url` for an external one |
| The hub logs bus connection errors | `kubectl -n agentihooks logs deployment/agentihooks-swarm-hub`; with the bundled NATS check its pod is ready, with an external NATS check `hub.bus.url` |
| The hub rollout does not finish and a hub pod stays `0/1` ready | The pod has not created its serving file, `/tmp/hub.serving` unless `hub.servingFile` names another path, because its hub has not subscribed to slot requests; the old pod keeps serving meanwhile. Read that pod's log and follow [Hub readiness troubleshooting](../reference/deployment-modes.md#hub-readiness-troubleshooting) |
| `helm upgrade` fails with `hub.servingFile is required` | The values set `hub.servingFile` empty; remove that override or set a path the hub can write |
| `helm upgrade` fails with `this release keeps its keys in Redis` or `names a Redis` | The older release kept its keys in a Redis; follow [Move a release off its Redis](#move-a-release-off-its-redis) |
| The move command stops with `the keys are not on redis, where a move to records starts`, or older swarms are missing after an update | The store in NATS is already in use beside the old Redis; follow [Bring old keys into a store that is already in use](#bring-old-keys-into-a-store-that-is-already-in-use) |
| `helm test` fails | `kubectl -n agentihooks logs agentihooks-swarm-ledger-healthz`; the ledger did not answer its health route |
| Hive agents get `403 forbidden` with `Host not allowed` on every ledger call, others still write | The address the hives use is not listed; add it to `ledger.allowedHosts`, see [Host names the ledger answers](#host-names-the-ledger-answers) |

A release name without `agentihooks-swarm` in it prefixes every resource with `<release>-agentihooks-swarm`; a name that contains it is used as is.
