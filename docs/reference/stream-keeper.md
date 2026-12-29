---
title: Stream keeper
parent: Reference
nav_order: 101
---

# Stream keeper

After a power cut the message servers can start again with a record stream that
has no leader. A copy whose snapshot is ahead of its records waits for a leader
and never stands for election; when most copies wait, nothing ends that by
itself, and every part of the swarm that reads the records waits with it. The
stream keeper, `scripts.stream_keeper`, sees this and brings the stream back by
the same steps every time. This page is for whoever deploys the keeper, reads
its journal or switches it from looking to acting.

## What it does

The keeper looks at every message server's monitor each five seconds. It keeps
every stream that has more than one copy, found from those pages on each look.
No list of names decides it: a stream that gains its second copy is kept from
the next look on, with no change of settings. A kept stream counts as due once
it has had no leader for `leaderless_s` seconds while the metadata has a leader
and every copy is in sight. For a due stream it:

1. Secures every copy into its rescue folder. A waiting copy is read as it stood
   before its server started, from the file server beside that message server.
2. Reads each secured copy with a lone `nats-server` and takes, for every
   subject, the record with the highest sequence.
3. Takes the waiting copies out of the stream's group, one at a time, until the
   stream leads. The next one goes only when no copy that stands with records
   counts the server of the last one in its group any more.
4. Holds the gate of the swarm, so no process works on records that are still
   being written back.
5. Writes back what the leading stream lacks and reads every subject back.
6. Opens the gate as the copies held it, as its last step.
7. Leaves the lines of the repair on the key beside the gate.

A write that reached a key after the stream came back is newer than any copy, so the keeper leaves that key alone. It
tells such a write by its place above the floor, the last record the leading copy held when it was secured. A copy that
becomes the leader also commits the entries of its own log that it had taken and not yet counted when it was secured,
and these stand above the floor too, though no write after the return made them. So before it writes back, the keeper
reads when the servers stored each record above the floor: one stored no later than the last record of the newest copy
is the leader's own log, and its key is written back like any other; a later one is a write after the return. The
journal line `own log` counts both. The scene `night-keeper-stands-own` of the power cut play shows it in every play:
it strands the older copy with writes that no other copy takes before it ends, of keys the other copies then write
again, and is red unless the newer record of each of those keys is written back.

A copy that led alone right before the outage holds writes in its own log that no other copy took, while the others
wrote other records at the same sequences. So above the floor a record is the newest copy's only where that copy holds
the same record at the same sequence. While the newest copy is open the keeper reads every sequence of the leader's
own log beside it and keeps those at which the copy holds another record or none: a key that shows such a record is
written back though it shows the copy's sequence, and a stream with a history gets every record of the newest copy at
such a sequence, though its key shows a higher one. The journal line `own log` counts them as `apart`.

The hour on a record is only as good as the clock that stamped it, and a server that starts after an outage with a
clock that is behind stamps a later write with an early hour. So the keeper asks a record itself first: one that the
newest copy holds as the same record at the same sequence is the leader's own log whatever hour it carries. For any
other it reads the hour every server names on its page beside its own clock, and lets the hour of the record decide
only when all stand within five seconds. Otherwise the record is left alone as a write after the return and the
journal says `clocks apart` with its alert.

The record of step 7 is one value on the key `_keeper` of the swarm's records, beside the gate: the newest hundred
lines of the journal that tell a repair of a stream, which are its steps, the leader's own log, the opening and every
alert line, each with the hour, the stream, the step and the rest in few words. The hub's outage watch reads it and
quotes the lines since an outage began in the item it leaves at the master seat. A keeper that acts therefore needs
the right to publish on `$KV.swarm-records._keeper`, beside its rights on the gate. A record the servers do not take
stays owed across the keeper's own start: the journal says `record not written` once for each reason, every later
look tries again, and the gate stays open meanwhile.

A step that fails after a copy was taken out stops the keeper for that stream:
the copies stay in the rescue folder, the gate stays held, and the journal says
where it stopped. Nothing is tried again for that stream until `stopped.json` is
removed from the stream's rescue folder. Until the first copy is taken out nothing
of the servers has changed: the copies are secured and read before that, and the
gate with them, as the newest copy of it holds it. A failure of any of these is
the line `not begun`, leaves no stopped stream, and the repair is tried again at
the next look.

The servers make a copy that was taken out anew on another server, and refuse
to take it out, peer remap failed, when they have none: three servers that hold
a copy each have no spare. On that refusal the keeper sets the stream to one
copy, which the servers do not refuse, takes the waiting copies out, and sets
the stream back to the copies it had once it leads; the servers then make the
missing copies anew on the servers they were taken from. The journal says
`lowered` before the stream is set to one copy and `raised` once its leader
answered with its own count again. A repair that stops between the two says
so, after the step lowered, and its stream may stand at one copy until a hand
sets it back. A keeper that acts therefore needs the
right to update the settings of the streams it keeps. With a server to spare
nothing of a stream's settings is changed.

The servers put the reader of a list on any copy of a stream, and a copy that
has not taken the last writes ends the list early and counts nothing left. So
the keeper takes the last record the stream counts before it lists, and when a
list ends below it asks the stream itself, whose leader answers, for the next
record above the end of the list. A record the stream had already counted means
the list is short: it is read again once no copy of the stream that is in sight
is behind its leader, or after `LEVEL_S` seconds, since the next reader may be
put on a copy still behind; `LIST_TRIES` times in all. No record, or one
written after the count, means the list is whole. Only the servers' answer that
no message was found counts as no record; their answer for a stream that is gone
is an error. Every list read again is the journal line `list read again`, with
the record it `ends` at and the record the stream `holds`. A list that
stays short is an error, never a shorter list, and the write back tries it
again with the line `mending again`, as does the first list of a repair of a
stream with a history. At the worst, with a copy in sight that never catches
up, one list waits `LIST_TRIES` less one times `LEVEL_S` seconds, three minutes,
and a write back tries five such lists before the repair stops.

## A stream that keeps a history

Step 5 keeps, for every subject, only the record with the highest sequence: whole
for a stream whose own settings keep one record a subject, but not for one that
keeps more, such as the events stream. Such a stream, read from its settings on
the servers' pages, is refused by default: the keeper writes it down once as
`refused` with its alert, starts no repair of it and opens the gate without it.

Settings that carry `mends_history` mend such a stream instead. The keeper finds
the secured copy with the highest last sequence, the newest copy, and lists its
records without their bodies. The leading stream is owed every one of them above
what it shows of that record's subject: all of them when the stream was made
anew, and for a kept stream also a record below the floor that the leading copy
lost. No older copy adds a record, so nothing the newest copy no longer held
comes back. The owed records are written back wave by wave in the order of the
sequences, each read from the newest copy's lone server and sent as the next
record of its subject; the writes of a wave end together when one of them fails.
The gate is never written back. A subject a write after the stream's return has
reached is left alone from there on and named as raced; only a write the servers
never answered counts as written when its subject then shows that same record.
Every wave is read back by its new sequences before the next one is written, so
a write that did not truly arrive stops the repair before the gate opens.

A record that the leading copy lost below a newer record of the same subject is
not written back, since it can not take its place in the order; it stays in the
secured copy. The keeper counts the records of every subject against the newest
copy at the end and writes the alert line `short of the newest copy` when the
stream holds fewer; it then goes on, since stopping would not bring that record
back.

## The keeper's memory

A lone server on a secured copy holds the whole list of its stream in memory,
and so does the keeper for every list it reads. A repair therefore holds one
copy open at a time: it reads the copies one after the other, merges each list
into the newest record of every subject as it reads it, and writes back from
one open copy at a time, only from the copies that hold what the stream lacks.
A lone server that does not start is started again by the write back, after the
same pause and with the same line `mending again` as a refusal of the servers.

A repair needs a base and a number of bytes for every key, `ROOM_BASE` and
`ROOM_PER_KEY` of the keeper's service module, measured in CI on real servers
for two sizes of a stream. A stream with a history is counted by its records,
`ROOM_PER_RECORD` each, measured the same way with every record the only one of
its key, and only by a keeper whose settings carry `mends_history`. A kept stream
with no copy in sight needs none. The keeper reads the memory it may hold from its
control group, or from `memory` in its settings, and writes the alert line
`too large to repair` once for a stream whose largest copy needs more. When such a stream is due the keeper refuses it and starts no repair:
one that outgrows its memory would end in the middle of its writes, with the
gate held. `streamKeeper.resources.limits.memory` of the chart is that room.

## Look only

A keeper whose settings carry `look_only` changes nothing. It holds no gate,
takes no copy out, writes no record, hands no lead over and tells no file
server anything. For each due stream it writes one journal line `would repair`
with the copies it sees, marked as an alert, and writes it again only after the
stream led in between. Run a new keeper this way first and read its journal
against the real state of the servers before `acts` is set.

## Deployment

The swarm chart renders the keeper when `streamKeeper.enabled` is true and the
release is not a hive: one pod on the chart image with a rescue volume that
stays, and the `nats-server` binary copied from `streamKeeper.server.image`,
which must be the release the message servers run.

| Value | Meaning |
|---|---|
| `streamKeeper.servers` | Each message server as `{name, monitor, store}`; `store` is the folder that holds its `jetstream` or the url of the file server beside it |
| `streamKeeper.acts` | `false`, the default, only looks |
| `streamKeeper.mendsHistory` | `false`, the default; mends a stream that keeps a history instead of refusing it |
| `streamKeeper.alertUrl` | The topic address that takes the line of the keeper's start and its alert lines, empty by default: nothing is sent. The lines leave beside the looks, so a topic that is slow or away holds no look back. `secretEnv` then also carries `NTFY_USER` and `NTFY_PASS` of a login that may write there |
| `streamKeeper.streams` | The streams whose lead belongs on `leadOn`, by default both record streams; it does not narrow what the keeper keeps |
| `streamKeeper.leadOn` | The server that should lead the streams of `streamKeeper.streams`, none when empty |
| `streamKeeper.secretEnv` | `AGENTIHOOKS_BUS_CREDENTIALS` of the keeper's own login, by secret reference |
| `streamKeeper.tokenSecret` | The secret and key of the token the file servers ask for |
| `streamKeeper.rescue` | Size and storage class of the rescue volume |

Each message server's pod carries two parts of the swarm image for the keeper, on the volume that holds the server's
`jetstream`:

| Part | Command | What it does |
|---|---|---|
| The step before the server's start | `python -m scripts.stream_keeper.files keep ROOT INTO` | Copies every stream whose own settings ask for more than one copy into a new folder under `INTO`, as the power cut left it. `INTO` holds at most three copies: a start that finds three makes no new one and removes none. It says `no copy` with the reason and ends well when it can not copy, so the server always starts |
| The file server beside the server | `python -m scripts.stream_keeper.files ROOT HOST:PORT TOKEN_FILE INTO` | Hands a stream's folder to the keeper, as it stands or as a copy from before a start holds it, and on the keeper's word that every stream leads keeps only the newest copy |

Only a keeper that acts gives that word. Beside a keeper that only looks the copies stay, so the fourth start after
the last word makes none.

The settings the pod reads name no address, so the keeper takes the address and
the login of the swarm from `AGENTIHOOKS_BUS_URL` and
`AGENTIHOOKS_BUS_CREDENTIALS`, as every other part does. A change of the
settings starts the pod again.

## The rights of a keeper that acts

`scripts.stream_keeper.rights` names what a keeper that acts publishes, for the
streams it keeps. Its login holds exactly this and no more:

| Right | For |
|---|---|
| `$JS.API.STREAM.INFO.<stream>` | The stream's state, its settings and the list of its subjects |
| `$JS.API.STREAM.MSG.GET.<stream>` | One record by its sequence or the last one of a subject |
| `$JS.API.STREAM.PEER.REMOVE.<stream>` | Taking a waiting copy out of the stream's group |
| `$JS.API.STREAM.UPDATE.<stream>` | One copy while copies are taken out, then the stream's own count again |
| `$JS.API.STREAM.LEADER.STEPDOWN.<stream>` | Handing the lead to the server `lead_on` names |
| `$JS.API.STREAM.PURGE.<stream>` | Starting a stream the servers made anew above every sequence a copy held |
| `$JS.API.CONSUMER.CREATE.<stream>` | The reader that lists the stream's records without their bodies |
| `$JS.API.CONSUMER.INFO.<stream>.*` | How far that reader came once the servers send nothing more |
| `$JS.FC.<stream>.*.*` | The reader's answers to the servers' flow control, asked for after a megabyte of a list |
| The stream's own subjects | The records written back, the gate, the keeper's record beside it and its filling |
| `$SYS.REQ.USER.INFO` | The ask for the rights of its own login, which the server it reached answers |

It subscribes to its own inbox alone for the answers. `rights.publishes` gives the
list for a mapping of stream names to their subjects. The play's scene
`night-keeper-login` repairs the played power cut with a login that holds that list
alone, on a store large enough for the servers to ask its reader for a flow control
answer, and asks with it for a stream's deletion, which the servers refuse. The
tests of the rights read every ask the keeper writes and every call it makes into
the JetStream library, so a new one that the list does not name is red.

The play signs its login from that list, so it never sees a login of the live
servers that lacks a subject. The keeper therefore asks the server it reached for
the rights of its own login when the streams it keeps change, and tells for each
kept stream which subjects of its repair no right covers or a right it is denied
meets: `rights.lacking` names them, `rights.covers` reads a right word for word, a
star for one word and a tail for one word or more, and `rights.meets` tells whether
a denied right and a subject name one subject in common. A stream so short is the
journal line `rights short`,
also while it leads and for a keeper that only looks. A keeper that acts refuses
such a stream when it is due, before anything is changed, leaves the gate as it
is and repairs the others. When no answer comes within two seconds, as for a
login that may not ask, the journal says `rights unread`, nothing is refused for
it, and the ask goes out again every `leaderless_s` until it is answered, so a
stream is due only after a second ask. When the answer comes the keeper says
`rights read` on its log with the count of the streams it keeps and of those its
login is short for, so a keeper whose login can repair every stream says so
and does not only stay silent.

## What it tells

Every line is JSON on the pod's standard output. Lines about a stream are also
kept in `journal.jsonl` of the rescue volume, with the hour, the stream and the
step.

A look that finds nothing writes no line. Each look that read the servers' pages
leaves its hour in `looks.json` of the rescue volume: the first and the last look
of the running keeper and their count. The next `started` line carries that file
as `looked_before` and takes it away, so the journal alone shows every stretch in
which no keeper looked, also after the pod and its log are gone, and a keeper that
never looked is followed by a start that names no look. A look whose hour can not
be written goes on.

| Line | Meaning |
|---|---|
| `started` | The keeper began: `look_only`, `keeps` with what it keeps, the machine it runs on, its rescue folder and the room that holds, and `looked_before` with the `first` and the `last` look of the keeper before it and their `count`, empty when that keeper never looked; kept in the journal |
| `first look` | The leader of each kept stream, the kept streams that keep a history as `history`, and the servers that gave no page, once after each start; a server that is not clustered has no raft page and is named silent |
| `rights read` | The servers answered the ask for the rights of the keeper's own login: `streams` counts the kept streams and `short` those whose repair the login may not publish every subject of; once after each start, again when the kept streams change and when an ask that had failed is answered; on the pod's standard output alone |
| `look not kept` | The hour of a look could not be written to the rescue volume, with `why`; once for as long as it lasts, on the pod's standard output alone, and the look goes on |
| `would repair` | Look only: the stream is due |
| `would refuse` | Look only: the stream is due, keeps a history and the settings do not carry `mends_history`, so a keeper that acts would refuse it; carries `alert`; or it is one the keeper would repair and needs more memory than the keeper may hold, with `why` `too large to repair`; or its login may not publish on every subject of its repair, which `why` says |
| `refused` | The stream is due and keeps more than one record a subject by its own settings, with no `mends_history`: the keeper's steps would keep only the newest of each, so it starts no repair and opens the gate without it; once, with `alert`; or it is due, one the keeper repairs, and needs more memory than the keeper may hold, with `why` `too large to repair`: no repair starts and the gate is left as it is; or it is due and the keeper's login may not publish on every subject of its repair, with `lacks` counting those subjects and `first` naming one: nothing is changed and the gate is left as it is |
| `rights short` | The keeper's login may not publish on every subject a repair of the stream asks: `lacks` counts the subjects no right of the login covers or a right it is denied meets, and `first` names one; once for as long as it lasts, with `alert`, also while the stream leads and by a keeper that only looks |
| `rights unread` | The servers gave no answer to the ask for the rights of the keeper's own login, and `why` names it; once for as long as it lasts, with `alert`; nothing is refused for it and the ask goes out again every `leaderless_s` |
| `mending again` | The servers refused or did not answer while records were written back, a list of the stream stayed short of what the stream holds, or a lone server on a copy did not start: `why` names it, and the write back is tried again after a pause |
| `seen`, `secured`, `read`, `begun`, `led`, `mended`, `opened` | The steps of a repair; `seen` also names the copies that wait as `waiting` and each copy's last record as `last`; `read` also carries each copy's own count of messages beside its subjects, and for a stream with a history `mended` also carries the name of the newest copy and how many of its records the stream was owed |
| `list read again` | A list of the stream ended before a record the stream holds and is read again: the record it `ends` at and the record the stream `holds` |
| `too large to repair` | A kept stream holds more keys, or for a stream with a history that the keeper mends more records, than a repair can take in the keeper's memory: `keys` of its largest copy, the bytes it `needs` and the `room` there is; once for as long as it lasts, with `alert` |
| `own log` | A leader that kept its records held records above the floor of the repair before anything was written back: `records` of them the servers stored no later than the last record of the `newest` copy, so they are the leader's own log and their keys are written back like any other; the rest of the `above` are writes after the return and their keys are left alone; `apart` counts the sequences of that own log at which the newest copy holds another record or none |
| `clocks apart` | A record above the floor that the newest copy does not hold at its sequence waited for its hour to say whether it is the leader's own log, and the clock of a server stood more than five seconds from the keeper's own or its page named no hour: `ahead` holds the seconds each server stood ahead, `records` how many such records were left alone as writes after the return. Nothing is written over them; the copies in the rescue folder still hold what they held |
| `short of the newest copy` | A stream with a history was mended and holds fewer records of a subject than its newest copy did: `records` and `subjects` count them, `first` names up to five subjects; the repair goes on; carries `alert` |
| `waits` | A stream has no leader and a copy is out of sight, so nothing is done; carries `alert` |
| `silent` | A server gave no page for `leaderless_s` seconds; once for as long as it lasts, with `alert` |
| `copies out of sight` | A kept stream leads and fewer copies than it wants were in sight for `leaderless_s` seconds, or no page shows a stream the keeper kept before while a server is silent, which it remembers across its own start; once for as long as it lasts, with the servers seen and `alert` |
| `same name in two accounts` | Two accounts hold a stream of this name, so the keeper takes neither for a stream it keeps; once for as long as it lasts, with `alert` |
| `not begun`, `stopped`, `look failed` | A repair or a look failed; each carries `alert` |
| `record not written` | The servers did not take the record the keeper leaves beside the open gate: `why` names it, once for each reason; every later look tries again |
| `alert not sent`, `alerts sent` | The topic did not take a line, once for each reason, and the lines kept for it have gone out |
| `alert refused` | The topic refused one line for good, so it is left and the later lines go on |
| `alert lines left out` | More than fifty lines waited for the topic: it was told how many only this journal holds |
| `no server takes the keeper's connection` | The keeper asks for its connection again every second; once for each reason, with `alert` |

## Tests

`tests/stream_keeper` holds the keeper's unit tests. `tests/chart_keeper.py`
holds how the chart renders it, and the kind proof starts it on the built image
with `ci/keeper-look-proof.sh`. The play that guards a release is described
under [Power cut gate at promotion](delivery-tiers.md#power-cut-gate-at-promotion).
