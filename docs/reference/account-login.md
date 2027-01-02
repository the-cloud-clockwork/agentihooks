---
title: Developer account login
parent: Reference
nav_order: 16
---

# Developer account login

Use the AgentiHooks login commands to register Claude and Codex subscription
accounts for routing. Run manual interactive logins in your own terminal: Claude's
upstream setup screen displays its credential. Never capture that screen in an
agent transcript or paste credentials into documentation.

## Account names

Use the target account's email as the slug argument. Both logins lowercase it,
replace `@` with `at`, and replace each remaining character outside `a-z` and
`0-9` with `_`. For example, `developer@example.com` becomes
`developeratexample_com`. Empty names, names starting with `_`, and the reserved
names `status`, `help`, `default`, and `api` are refused.

The commands below contain account names only.

## Claude login

```bash
agentihooks claude login developer@example.com
```

`agentihooks claude login [slug] [--openbao | --no-openbao]` runs
`claude setup-token`, captures its subscription token, and stores it under
`AH_CC_TOKEN_<slug>` in the managed shell block. With no slug, an interactive
terminal prompts for one; without a terminal it exits with usage. The browser
chooses the signed-in account, so use a private window for the intended account.
A failed setup or missing token leaves storage unchanged.

Claude login does not set the refresh authority flag. Other
`agentihooks claude` invocations retain their normal routing behavior.

## Master claude ai login

```bash
agentihooks claude login --master
```

The master login is always on: no setting turns it off, and it needs no quota
token to be set. A master launch on a claude ai route starts on a stored login
or refuses; it never runs on a quota token. A swarm config
saved with the former per swarm `master_claude_login` field loads without it;
`agentihooks swarm <slug> set` no longer takes `master-claude-login`. A
launch with no other live master, no login in the one home and no recovery
copy adopts the single former per swarm login under
`$AGENTIHOOKS_HOME/master-claude/<slug>/claude` into the home and removes that
swarm's folder. Several such logins refuse the launch naming every path, and
the operator keeps one; a former login still held by a live master refuses
naming its path. With no login to use or adopt, the launch refuses without
building an empty home. Recovery copies under
`secret/agentihooks/master-claude/<slug>` are no longer read.

Every Claude master of every swarm, the front door `master@<slug>` and the
backend seats `master-2@<slug>` and up, launches and resumes with
`--route claude-ai` on the login kept in the private folder of its slot,
`$AGENTIHOOKS_HOME/master-login/claude` for slot 1. That folder holds the login file and
the account file and nothing of the profile. The session runs in a folder of
its own, `$AGENTIHOOKS_HOME/claude-ai/<name>/claude`, whose entries are links
to its rendered master profile, as a standalone session on a stored login
does. What an older version copied into the login folder is set aside beside
it as `copy-<time>`, never deleted, and not while another holder may still be
running inside it. A master launched from an order on an explicit subscription
or API route takes the login too. Every Claude master registers Remote Control at
its launch and its resume, titled with its own seat number: the front door as
`master 1 · <slug>`, the Doctor's included, the next as `master 2 · <slug>` and so
on, so a phone reaches each of them. A running master gets it at its next normal
recycle. The swarm gives none to a slave, a worker, a Codex master or a master whose
launch landed on a token or the API. The fresh session check
`master-remote-control-seats` reads the same. `CLAUDE_CONFIG_DIR` points at the
session's own folder and `CLAUDE_SECURESTORAGE_CONFIG_DIR` at the login folder,
the session gets
`--settings {"forceLoginMethod":"claudeai"}`, and its environment drops routed
OAuth tokens, API keys, custom endpoints and provider selectors. Settings that
bring back a credential, an `apiKeyHelper` or another login method refuse the
launch. The launch declares its login account as the master account of that slot
(`agentihooks balance master-account`) and replaces another account declared
there. While the master runs, workers stop on that account at 70% of the week
left; see
[the worker line](../pillars/load-balancing.md#the-worker-line).
A Claude slave runs on the slot of its master, or waits. Engineers, CI agents,
planners and Codex masters never take this route.

`agentihooks claude login --master` takes no slug and runs `claude auth login`
in the first empty slot; `--slot N` logs slot N in again. Up to
`AGENTIHOOKS_MASTER_LOGIN_SLOTS` logins are stored (default 5), slot 1 in
`$AGENTIHOOKS_HOME/master-login/claude` and slot N in
`$AGENTIHOOKS_HOME/master-login-N/claude`, each with its own OpenBao record,
`secret/agentihooks/master-claude-login` and
`secret/agentihooks/master-claude-login-N`. `--list` prints each stored login,
its account and Chrome profile, the live master holding it, its five hour and week usage, the date its
sign in ends and the last renewal try with its result; `--remove N` deletes a free login
and clears its record. A login command refuses while a master or another login
command holds that slot. Native Claude is the only refresher of the login.
`--renew` is the form for a held slot, see [below](#sign-in-again-while-sessions-run).

Every master of a hive uses one current slot, and several masters share it. They
stay on it until 98% of its week is used, or `AGENTIHOOKS_HANDOFF_WEEK_PCT` when
that is lower, or until the primary login is down to its reserve. Then they take
the next numbered slot with room, going round to slot 1 after the last, never the
login with the most room. A week that starts again does not pull them back, and no
five hour window moves them. A login that fails its check is passed over for that
launch and the current slot stays.

The hive daemon keeps the current slot in the hive record as
`master_login_current`, its slot number and account, one value for every pod of
the hive. It writes the field only when it is new or moves, lists `master_logins`
from that slot on, and copies it to `$AGENTIHOOKS_HOME/master-login.current`, which
launches on that machine read. A hive with no current slot starts on the first
login of `AGENTIHOOKS_MASTER_LOGIN_ORDER`, else on the slot `--slot N` last logged
in, else on the lowest. The slot taken is then checked with
`claude auth status --text`. A valid login ends the chain.

Hive heartbeats advertise `master_login_enabled` separately from the stored
`master_login` account. A hive can accept private recovery with an
empty inventory; the account remains unknown until the verified native or
subscription launch reports it.

A master or slave start uses a stored login; it opens no browser sign in and
waits for no browser authorization. A master tries the next stored login when
one is refused, then refuses the start if none passes. A slave uses its master's
slot or waits. Every start keeps its five minute launch deadline, including the
inner launch reserve.

The fresh session check `master-start-keeps-five-minutes` asks the installed
launcher for the normal master, slave and Codex deadlines. It captures the launch
call in an isolated folder without starting a session, and checks the five minute
outer deadline, the inner reserve and each harness's route timeout.

The explicit login command creates a stored login. The
[renewal command](#sign-in-again-while-sessions-run) and the
[hourly login clock](#renewal-by-the-clock) sign an existing slot in again when
its login is ending or refused. They run separately from a start and keep their
own browser authorization times. In a terminal the person there authorizes the
sign in; unattended renewal uses the browser of the account as
[described below](#the-authorization-page-in-the-browser-of-the-account).

At 98% of the week the quota policy hands the master's seat off, and the successor
runs the same chain on the next slot with room. The five hour window never moves a
seat.

### One login in OpenBao

The record of a slot in OpenBao is the login of that slot for every machine. Two
logins are ordered by their own dates: the end date of the sign in first, which
only a new sign in moves, then the end of the access, which each renewal moves.
The holder epoch of a claim is kept in the record for the provenance file and
orders nothing: a newer login of any machine is published, and an older login
never replaces a newer one, in the record or in a slot folder, forced or not.
The record is compared and written in one check-and-set step, so a login another
machine published in between is not replaced either. A login saved without its
sign in end date is ordered by the end of its access alone. Taking the stored
login keeps every other entry of the login file.

The record names its `renewer`, the machine whose keeper renews the login. No
slot folder holds the renewal key, on the renewer as on every other machine, so
the Claude Code of a session cannot renew, cannot be refused and cannot empty the
login file. The key lies in the record and, for the seconds of one renewal, in
the keeper's own folder beside the slot.

With `OPENBAO_URL` and `OPENBAO_TOKEN` set, a slot and its record are brought to
one login at each master launch, at each Stop of a session on the slot, and by:

```bash
agentihooks claude login --master --sync --slot 1 --read
agentihooks claude login --master --sync --slot 1
```

The sync publishes a newer local login that carries its renewal key, or takes
the stored one this machine should hold, also while masters and slaves hold the
slot: the file is replaced in one step and a running session reads it again.
A slot that still holds a key, from a sign in made inside it or from an older
version, publishes its login when it is newer and loses the key at the next sync.
`--read` changes nothing. Each prints one line with the way, `publish`, `take`
or `current`, and for the slot here and for the record a short digest of the
access key and the time that access ends, never a key:

```text
master login slot 1 (operatoratexample_com): publish, read only; here 3f9a1c0b77d2 access ends 2026-12-26T22:58:08Z; stored 914479f125bb access ends 2026-12-26T15:03:06Z
```

Exit 1 with the way `not published` means the record could not be written, and
with `another account, left alone` that the slot here and its record hold logins
of two accounts and the one here is no older, or a session of this machine
reads or holds it: it stays, it is never published, and only a sign in with
`agentihooks claude login --master --slot N` puts another account into a record.

A slot that holds the former login of its slot follows its record: a login of
another account that is older by its own dates than the stored one is replaced
by the stored login, way `take`, also by the keeper of a cluster pod, which holds
it without the renewal key. Each former login is first kept aside, whole, in a
private file of its own beside the slot, `former-login-<time>.json`; the keeper
drops such a file once the slot holds the login of its record, the sign in of
the kept login ended by its own date, when its renewal key is dead, and its
account signed in anew: the record of some slot holds a newer login of that
account that the service did not refuse. One saved without that date, or whose
account did not sign in anew, stays, and `agentihooks claude login --remove N`
removes them with the slot. While a session of this machine reads the slot, or a live holder
claimed it, the login here stays, whatever its state, with one exception.

Masters and slaves that can only show `Login expired` are healed from the record:
where the slot is the one the masters use now, every live holder of it is a master
or a slave, and the login here ended with no renewal key, the stored login is
taken under them and their names are noted beside the slot. A session that still
works, a worker and any other slot stay. At its next beat the hive service of that
machine writes the account of the slot into the swarm record of each such session,
prints one line and leaves one information line at the front door seat, with
session and slot. No reader of the process account gets an exception: the tick's
own check then asks such a master for its handoff, with the operator hold in
force, and retires such a slave, so the successor starts on the new account and
the 70 percent rule reads the right one. Until it ends, such a session files no
quota reading.

```bash
python -m scripts.feature_checks.login_moved_sessions
```

The live check plays this on a throwaway folder with made up logins and a made
up record, and ends with a line that starts with `ok` when every step held.
Without `OPENBAO_URL` and `OPENBAO_TOKEN` the command refuses with exit 1, and
a record that could not be read ends it with `record not read`, exit 1, and no
change. `--read` needs `--sync`, `--sync` needs `--master`, and a slot outside
1 to `AGENTIHOOKS_MASTER_LOGIN_SLOTS` exits 2.

```bash
python -m scripts.feature_checks.master_login_one_store
```

The live check reads every slot that holds a login file on the machine against
its record and prints one line a slot, digests and times only. It exits 1 when a
slot holds the renewal key of a stored login, holds a
login file without an access key while the record holds a login, holds a
login whose access ended while the record holds a newer one, or holds a login
whose access ended while a session on the machine reads it. A slot whose access
ended with no session on it reads `ended`, never `ok`, and does not fail the
check.
Without `--slot` the slot `--slot N` last logged in is synced. A slot with no
login file on the machine is left alone; a launch restores it from the record.

### Sign in again while sessions run

```bash
agentihooks claude login --master --renew --slot 1
```

Native Claude signs in within a private folder beside the slot, `renew` in the slot's
root, so masters and slaves keep running on the slot. The new login is stored only
when all of this holds:

- it belongs to the account of the slot;
- `claude auth status --text` reads it as a Claude account and the service answers one
  short turn on it, or names the usage limit of the account;
- its sign in ends later than the one of the slot and the one of the record.

It then goes to the record the way every login does, this machine becomes its renewer,
and the slot takes it at once. The record is read back after the write, and the last line says that the login is
saved in OpenBao. When the record does not hold it, or cannot be read, the line says so and the command exits 1.
Every other machine takes the login at its next sync. The
command needs `OPENBAO_URL` and `OPENBAO_TOKEN`, and a login of the slot on this
machine. Without `--slot` it renews the slot in use.

On a terminal native Claude shows its link to the person there. Without one, the page is
clicked in the browser of the account, as the next section describes, and the link is
printed nowhere. A captcha or a signed out browser needs a person: run the command on a
terminal.

Every other end removes the private folder, leaves the slot and its holders as they were, writes nothing to the
record unless only the read back failed, and exits 1 with one line:

```text
agentihooks claude login: master login slot 1 is unchanged: the browser authorization ended in captcha
```

One renewal runs at a time on a machine. What a killed one left is removed by the next. The clock and a renewal without
a terminal also hold one lease in the shared hive records, so they run on one machine at a time across all of them. While
another machine holds it, or while the records do not answer, the command changes nothing and names the reason, and the
clock starts nothing until its next hourly check. A machine that died frees the lease after 90 seconds. A person at a
terminal is not held by it.

Each renewal, by hand or by the clock, writes its time before the sign in starts and its result after it to
`$AGENTIHOOKS_HOME/login-tries.json`, one entry a slot and no key. A try that was killed stays there as
`started, no result yet`.

### Renewal by the clock

The hourly login check starts the renewal by itself, in a process of its own, and waits for nothing. A slot is due:

- from seven days before its sign in ends, and after it ended;
- at once when its login was refused before that date: it failed the check of a launch, its renewal was refused, or
  Claude Code emptied its file.

A refused login comes first, then the one that ends first. One slot is renewed at a time on a machine, one in each
hourly check, and a slot waits six hours after each try. A browser that is closed is tried again then.

A slot whose login a live process on the machine reads waits longer, since nobody knows yet whether a new sign in ends
the login of running sessions:

| When | It starts |
|---|---|
| The last try of some slot on this machine signed in again, by the clock or by hand | From 02:00 to 04:59 UTC |
| Its login ends within four and a half days | From 02:00 to 04:59 UTC |
| Its login ends within three and a half days | At any hour |
| The operator typed in any session of this machine less than five minutes ago | At a later hourly check, whatever the other rows say |

A success on a free slot shows that the sign in works, not that running sessions survive it. A login whose
renewal was refused or whose file was emptied has nothing left to lose and is signed in at once, read or not. One that
only failed its check waits like any other while it is read, since a check fails also when the service gives no answer
in time. The prompt hook keeps the time the operator last typed in
`$AGENTIHOOKS_HOME/operator-typed.at`, for sessions of a swarm and for his own. A slot that waits writes one line to
`login-check.log` with the check that starts it, once for each end date, and `$AGENTIHOOKS_HOME/login-waits.json` keeps
what was said. A session on another machine that reads the same account counts like one of this machine.

No slot is tried while a master or a slave of any machine sits on its login. Every slot is protected while that cannot
be told: a machine with a member record or a hive record that does not beat, a store that cannot be read, or a Claude
session of this machine whose environment cannot be read. A session that names neither `CLAUDE_CONFIG_DIR` nor
`CLAUDE_SECURESTORAGE_CONFIG_DIR` runs on the plain home and protects no slot. A name that stands only in the table of
old hosts protects none. The login of a hive member may not read the member records, so its
machine asks the hub for the machine names, and a hub that gives no answer, or runs an older release, protects every
slot too. `agentihooks claude login --master --list` names the reason beside the slot.

A slot is tried only on a machine that holds the browser of its account: a valid row in its local Chrome map, every
variable its server refers to, and the command of that server. The scheduler service has a bare environment, so the
clock asks the operator's login shell for a variable that is not set, and looks for the command on the `PATH`. When the table names the account and one of them is still missing, each
check writes one line to `login-check.log` with the slot and the names of what is missing, never a value. Before the
sign in the process takes a newer login another machine stored, and then leaves the slot alone.

The Swarm page shows the end date, the last try and its result for each slot in the Hives panel, from what each hive
reports, and `--list` shows them for this machine. Both say `in use` for a slot a live process reads, with the number of
its Claude sessions, and until when its renewal waits for them. `--list` calls a slot `free` only when no master holds
it and no process of this machine reads it.

### History of a login

Each login keeps a history of four events, so an early end can be explained:

| Event | When a row is added |
|---|---|
| `login` | a sign in ended well: `--master`, `--renew` or the browser sign in of a launch |
| `refresh` | this machine stored a login of the same sign in with a later access end |
| `restored` | the stored login replaced the copy of this machine |
| `refused` | the launch check failed (`launch check`), also when the check got no answer, or the service refused the key of a renewal (`renewal key`) |

A row holds the time, the machine, the account and the two end dates of the login, never a key, a part of one or a
digest of one. The newest 100 rows of each event are kept. `--master --list` prints the newest five rows below each
login; `--master --list --slot N` prints all rows of slot N, also when the slot holds no login any more.

A machine writes its rows to `history.json` beside the slot at the event. The keeper of a hive carries new rows into
`secret/agentihooks/master-claude-login-history-N` at its next pass, within about a minute, and the list reads that
record together with the rows of its own machine. When the store lost the newest version of that record, after a power
cut for example, the list reads the version before it, and the next pass with a new row writes the record again with
every row its machine keeps. With no OpenBao, or while it does not answer, the list shows this machine only. Claude Code
refreshes a login inside a session as well; that row appears when the machine next stores the login, so with no OpenBao
there is no `refresh` row. `--remove N` keeps the history.

### One renewer at a time

Claude Code renews a login by itself when its access ends within five minutes,
and it empties the login file when the renewal is refused. Two senders of the
same renewal key lose the login, whether they are two machines or two writers of
one login file. So the key lies in one place, the record, and the `renewer` of
the record is the lock every machine shares: only the keeper of that machine
takes the key out, into a folder of its own that no session reads, and one
check-and-set write in OpenBao decides who it
is. The `renewer` field is a lease: a machine takes the renewal only where no
machine holds it, when the record names no renewer or the named renewer is
silent. A renewer is silent when the access of the stored login ends within two
minutes, or has ended, and the record still holds that login, though the renewer
should have renewed it from five minutes before the end. So a workstation that
is off hands the renewal to the other machine, one holder at a time; when the
first machine is back it renews nothing.

The record carries two more fields beside the renewer. `asked` says when the
renewal was last taken and by which pass: its time, then the process and a
random part. Every request starts with one check-and-set write that sets it,
only while the record still holds the login the pass read, and the pass goes on
only when the record then holds exactly its own value. For 90 seconds after it
nobody takes the renewal or sends the key again, not the renewer either, so two
machines that want one slot in the same second, and two passes of one machine,
send its key once. The time is read at that write, and a pass that then waits
more than 10 seconds for the slot sends nothing, so the 90 seconds cover the
whole request, a probe of 45 seconds and one renewal of 30 begun at its limit.
Once the request ended without a new login the pass closes it: the time alone
stays in the field. An open request holds back every other machine for as long as
it is open, because the answer may lie in the folder of the machine that asked;
that machine settles it at its next pass. A value that is no time, or lies more
than 90 seconds ahead, holds nothing back. A launch that takes the renewal sets the field too, though it
sends nothing: the session it starts may. `refused` is the digest of a login
whose renewal key the service refused: no machine sends that key or takes its
renewal again, every machine holds that login without its renewal key, and a
new sign in, which is another login, clears the mark by itself. The keeper keeps
the mark beside the slot as well, in `renewal-refused.json`, where the hourly
clock reads it, so the clock signs such a slot in again on whichever machine
holds its browser.

A hive in a cluster pod never takes the renewal, never names itself the renewer
when it publishes a newer login, and holds every login without its renewal key,
though a login file lies there. Only a machine outside the cluster renews: the
workstation and a member machine. The hive service of a pod is told by
`KUBERNETES_SERVICE_HOST`; the sessions of the pod never see that variable, so
the start script of the pod hands them `AGENTIHOOKS_HIVE_CLUSTER_POD` with the
other container settings.

A renewal key works once. A process that is ended after it sent the key and before
it saved the answer loses the login, and Claude Code sends the same key again when
only the answer was lost; the service then refuses the key and ends the login. So
our own code waits for a running renewal. A hive on a moved checkout restarts, and
a stopped hive service ends, after a running pass of its keeper: the restart waits
ten minutes at most, the stop eighty seconds, and the unit's `KillMode=process` keeps
systemd from signalling the renewal itself. `terminate-agent` and the end of a
retired or recycled seat send their first signal once no slot of this machine
renews, thirty seconds later at most. Claude Code marks a renewal by the folder `.oauth_refresh.lock` in the
folder that holds the login it renews: the keeper's `renewal` folder beside the
slot, or the slot's `claude` folder on a machine with no store. A lost answer, a
renewal that outlasts these waits, a crash or a forced kill can still lose a login.
The time limit of a probe does not end Claude Code while that lock folder stands
either, unless it stands five minutes longer, when no request runs any more.
Claude Code itself gives one request 30 seconds; the answer to a slower one is
lost inside it, and no setting of ours changes that.

Claude Code blanks both keys of the login file when the service refused the key.
The keeper that sent the key reads that in its own folder and marks the login as
refused in its record, so no machine sends the spent key again.

The hive service keeps the logins, one pass a minute over every slot that holds
a login file on the machine, whether a session reads the slot or not:

1. It syncs the slot with its record, as the command does.
2. Where the stored login is about to end, within five minutes for its renewer
   and within two for every other machine, it takes the renewal for one request
   and writes the whole login the record holds into its own folder, `renewal`
   beside the slot's `claude` folder. It never sends a login the record does not
   hold, and what the slot's own login file holds decides nothing.
3. It lets Claude Code renew that login there: one small request with that
   folder as config and login folder, under Claude Code's own lock. It then
   publishes the renewed login from that folder, takes the login file out of it
   once the record holds the login, and brings the slot to the record. A renewed
   login the record did not take, because OpenBao did not answer, stays in that
   folder: the next pass publishes it before anything else and sends no key
   until then. A login that came back from the renewal of the record's own login
   takes its place whatever its dates say, because the old key is spent once the
   service answered: the service may name a sooner end of the sign in with each
   renewal, and Claude Code keeps the sooner one. The end of the sign in orders
   only logins of unknown origin. A login with a renewal key that has no place in
   the record is never deleted: it is kept beside the slot as
   `unplaced-login-TIME.json`, its path is printed, and the front door seat of
   every running swarm gets one inbox item for it. `--remove` takes that file
   away with the slot. A pass that sent nothing itself leaves a login file it finds
   there while the request of another pass may be under way, 90 seconds from
   the lease. Removing a slot takes the login file out of that folder, and a
   renewal that ends after the removal stores nothing. Every other machine takes the renewed login
   at its next pass, normally before its copy ends. The service may refuse the
   old access as soon as the login is renewed, whatever its end date says, so a
   session on another machine can be refused in the seconds before that pass.
   It then shows the line of the next section and goes on by itself.
4. Refused means the service refused the key, which Claude Code answers by
   blanking both keys of the login file in that folder. The pass then marks the login in its record, unless
   the record holds another login by then, and takes the stored login again. A
   request that ended without a login, through an error status, a lost
   connection, a timeout or a busy service, marks nothing. The key goes out again
   after the 90 seconds, as often as it takes: giving the login up would lose it
   for certain, and one more request saves it whenever the key was not spent. A
   spent key has nothing left to lose, since the service ends the old access as it
   renews.
5. A hive that is no member tells the front door seat of every running swarm of
   a marked login: one inbox item a swarm, under an id fixed by swarm, slot and
   login, so two machines and many passes leave one item. It names the slot, the
   account, the digest and the command that signs the slot in again. While no
   swarm runs, nothing is sent and the login is told later.

A fault on one slot, such as a folder that cannot be written, is printed with
its slot number and leaves the pass to the other slots.

A launch takes no renewal for its session, since no session renews. A launch
whose login fails its check, a front door launch on its first slot included,
runs one keeper pass over that slot before it gives the slot up: a slot that lay idle past the end of its access is renewed there,
in the keeper's own folder and under the same lease as every pass, and the
check runs again. Where another pass has that request under way the launch
sends nothing and takes its outcome, awaited 90 seconds at most. A fault of the
pass is named and stops no launch, and a cluster pod sends no key. A session
keeps sending its access key up to the real end and never empties the file; it
reads a replaced file by itself, with no restart.

### A session that shows Login expired or OAuth token revoked

A master or slave whose login ended, or whose login file was emptied, stops at
`Login expired · Please run /login`. One whose access was refused before its end
stops at `OAuth token revoked · Please run /login`. The hive service of its own
machine reads the pane of every Claude master and slave it runs at each beat,
every 15 seconds, and acts when one of these lines is the whole last reply:

1. The front door seat of the session's swarm gets one inbox item for the
   episode. It is sent under the session's own name, so a member machine can
   send it, and its id is fixed by swarm, session and the start of the episode.
2. The keeper pass of the master logins runs at once instead of waiting for its
   minute, and takes the stored login again.
3. Once the slot of the session holds an access that has not ended and nothing
   is typed in its pane, the session is told to go on, at most once a minute,
   until the line is gone.
4. A session that shows `OAuth token revoked` is told only when its slot holds
   another login than the refused one, and once for each login, so an account
   that is really revoked is not told again and again. A login that came into the
   slot up to a minute before the line was first seen counts as another one: the
   keeper may replace the file between the refusal and the beat that sees it.

The episodes are kept in `login-screens.json` under the agentihooks home, so a
restart of the hive service tells nobody twice. `slot-logins.json` beside it
names the login of each slot by the short digest of its access key, with the
time it replaced another one there and the sessions told on it. Each session is
handled on its own: a fault for one is printed, keeps its episode and leaves the
others their beat, and the file is written as the episodes change. An episode of
a session that one beat does not list is carried on, and an episode ends by
itself after a day, when a session that still shows the line starts a new one.
The play of this step runs on a throwaway folder with a made up login and
touches no real one:

```bash
python -m scripts.feature_checks.login_expired_screen
```

### The Chrome profile of a slot

The first sign in lists this computer's signed-in Chrome profiles with their
directory, name and email. Pick a directory there, or pass it without a prompt:

```bash
agentihooks claude login --master --slot 1 --chrome-profile Default
```

Profiles come from Chrome's Local State on Linux and macOS. A machine whose
Chrome keeps its data elsewhere names that folder in
`AGENTIHOOKS_LOGIN_CHROME_FOLDER`, such as `~/.config/google-chrome-hive`; unset
means the folder of the system. A folder on a Windows drive is not read on
Linux. A saved row keeps its folder, so set the browser of the slot again after
the setting changes. An existing slot accepts only a profile signed in to its account. The
returned login must also match that account before the saved login changes.
The sign in runs in a private folder while the previous login stays in place.

After a successful sign in, this machine remembers the slot, account, profile
directory and name in `$AGENTIHOOKS_HOME/login-slot-browsers.json`. This readable
map contains no credentials and never goes into OpenBao. Later sign ins and
renewals open Chrome with that exact `--profile-directory`, including when the
default browser last used another profile. Two profiles of one account remain
separate choices.

Show the map, or change an existing slot's profile without signing in again:

```bash
agentihooks claude login --master --browser-map
agentihooks claude login --master --slot 1 --set-browser --chrome-profile Default
```

A deleted profile or changed Chrome account makes its row stale. The attended
command names the account and lists the profiles again; use `--chrome-profile`
to select its signed-in profile. The clock starts nothing without a valid row.
On a computer without Chrome the native sign-in link remains printed for copying
by hand, and the default browser is not opened. A returned account creates a row
only when it identifies one local profile unambiguously; otherwise the next
attended sign in asks again. A failed sign in writes no row.

### The authorization page in the browser of the account

`scripts/master_login_browser.py` clicks the authorization page of a new sign in
with nobody at the keyboard. `authorize(link, account, environ)` returns one
outcome, and so does the command, which reads the link on stdin so that it stands
in no argument:

```bash
python -m scripts.master_login_browser operator@example.com < link-file
```

Automatic authorization uses the same machine map. When a row is first saved,
an existing bundle `login-browsers.json` entry can supply its browser server
name and bundle profile. These become metadata of that row; authorization
does not read the old table. The server definition still comes from that
profile's `.mcp.json`, and every `${NAME}` it refers to must be set where the
command runs. A valid Chrome row is required before any authorization link
opens, even when the browser server is configured.

Pass `--browser-server NAME` with profile selection or `--set-browser` to record
an installed browser server directly in that row. This also configures a new
slot for automatic authorization without creating the old table; choose the
server connected to the selected Chrome profile. A Chrome that already runs with
a debugging address is joined by a server with `--cdp-endpoint`, such as
`http://127.0.0.1:9222`. Chrome needs the `DISPLAY` of its desktop to hand the
link to the running one, so a machine that signs in by the clock sets that
variable beside the folder. The agent can only select
the tab already opened there and refuses when that connection cannot see it.

One short Claude session on a pool token gets that one server and four of its
tools: tabs, snapshot, find and click. It has no tool that types, navigates, runs
page code or reads a file. Chrome opens the link in the mapped profile; the session
selects that exact existing tab or refuses, then reads the account the page
shows, clicks authorize when it is the right one, and closes its tab. It solves no
CAPTCHA and never signs out. It reports what it saw, and code decides:

| Outcome | When |
|---|---|
| `success` | The page of the right account was clicked and is gone |
| `captcha` | A CAPTCHA stands in place of the page or came after the click |
| `signed_out` | Claude ai asks to sign in without a Google button, or Google asks for a password, a code, a phone or another proof, or shows the account as signed out |
| `wrong_account` | The page shows another account, or none, or Google does not list the account |
| `browser_not_reachable` | No row or token for the account on this machine, or the browser opened no page |
| `timeout` | The limit of 300 seconds passed, or the page never came to an authorization |

When claude ai asks to sign in and offers Continue with Google, the session clicks
that button once and follows Google in the tab or in its small window. It picks the
entry whose address is exactly the one of the login, only while Google shows it as
signed in, confirms the question to go on to Claude and then works the authorization
page. It adds and switches no Google account.

`browser_not_reachable` and `timeout` are worth another try later. `captcha` and
`signed_out` need a person.

The session is not saved, its output is read from a pipe, and the page snapshots of
the browser server go to a folder that is removed with it. A link that returns to
`localhost` shows no code to anyone. A link that ends on a code page has the session
click its Copy button, so that code passes through the session's context: prefer the
first kind.

### Warning before a login ends

Native Claude stores the date on which a claude ai login ends beside the login
itself, about 28 days after the sign in. It renews the access part every eight
hours by itself, and no renewal moves the end date. A login can therefore not be
kept past that date without a new sign in, so agentihooks warns the masters
ahead of it.

An hourly cron on the agentihooks scheduler reads that date for each login
stored on the computer, with no master session needed. Every
`agentihooks init` registers it, one per computer. Each start of a master or its
slave runs the same check, and so does one stop a day. A login that ends within
three days gives one message to the front door master seat of each open
swarm, a paused one included, and one more once it has ended. No mail is sent. The text names the slot,
the account, the end date, the command that signs in again, the last renewal try with
its result, and the other stored logins. After a captcha or a signed out browser it
says that a person is needed.

### Notice when only the operator signs a login in

A renewal that ends in a captcha or a signed out browser is told at once, whatever the login's end
date is. The front door master seat of each open swarm gets one inbox item with the slot, its account,
how many other logins have room and the command to run on a terminal,
`agentihooks claude login --master --renew --slot N`, the next live master in its place while that seat is
empty. A running expert whose mission is the logins gets it too. Each hears of one login once, until it is
signed in again. A renewal that timed out or found no browser tells nobody, since the clock tries it again.

The operator gets no mail while any master login answers, that is, while it was not refused and its end
date has not passed. A login only a computer that is off holds counts by its last report. Once none answers any more he gets one mail, `No master claude.ai login that answers is
left`, for one login only a person signs in, the first with room. It says what broke, when that login was last
signed in, that this sign in had not run out while its end date is ahead, and the one command.

A second notice starts with `Critical`. It goes out once, by inbox only, when the login in use has less than
a day of room at the rate of its last six hours and no login of any computer has room. No master starts
on a pool token then, and the front door goes on with the first login that has room.

Each computer keeps what it knows of its logins in the swarm store at the hourly check.
`agentihooks progress-email logins <repo>` puts them together in the one line the progress mail
carries.

The check only reads the stored date. It does not call Claude, does not refresh a
login and takes no slot's lock. A login that is revoked before its end date, or
stored without one, is not announced here: the launch that finds it refused
sends the existing expiry alert, and the clock renews it.

A message that could not be sent is tried again at the next check. The record of
the warnings is `expiry-warning.json` in the slot's folder. Each check writes the
time, slots, account names and end dates it read to
`$AGENTIHOOKS_HOME/login-check.json`. Neither file holds a credential. A
computer with no stored master login warns nobody.

## Live sessions on a claude ai login

```bash
agentihooks claude --route claude-ai
agentihooks claude --route claude-ai --slot 2 -r
agentihooks init-agent --dir ~/dev/project -- --route claude-ai
```

Route `claude-ai` launches a live session, also called a live login, live
agent or interactive agent: a normal standalone session, outside any swarm
seat, on one of the stored master claude ai logins instead of a quota token.
`init-agent -- --route claude-ai` with no `--agent` resolves to Claude, never
Codex rotation.

- **Choice.** Logins are tried in the order masters use: the hive's current slot
  first, then the next numbers and round. On a machine with no current slot yet,
  the first login of `AGENTIHOOKS_MASTER_LOGIN_ORDER` (a comma list of emails, for
  example `operator@example.com,second@example.com`) comes first. That first entry
  is the primary login: at or under `AGENTIHOOKS_PRIMARY_LOGIN_RESERVE_PCT`
  (default 2) of its week left, it moves behind the other logins. A login with 98%
  of its week used also moves behind the others. Quota only orders the
  logins: the route is a force, so when every login is spent it still launches
  on the first in order that passes its `claude auth status --text` check and
  prints `[agenti] <reason>; routing on it anyway` on stderr. A login whose
  status check fails is skipped. A slot with only an
  OpenBao copy is restored into its home first, unless a master holds that
  slot.
- **Chosen slot.** `--slot N` (or `--slot=N`) tries only stored slot `N`,
  ignoring the order and whatever quota it has left; only its status check
  applies. When that check fails the launch refuses with its reason and tries
  no other slot; an empty slot refuses with `master login slot N holds no login`,
  and a value outside 1 to `AGENTIHOOKS_MASTER_LOGIN_SLOTS` with
  `master login slot N is outside 1 to <cap>`. The flag never reaches Claude.
  `agentihooks claude login --master --list` shows which account each slot
  holds. A Claude master ignores it.
- **Master slots stay free.** The session never writes the slot's claim, so a
  master launch takes the same slot as if the session were not there. It runs
  in its own home, `$AGENTIHOOKS_HOME/claude-ai/<name>/claude`, where `<name>` is
  the agent name as an account slug (`s-251025` becomes `s_251025`, and
  `pid_<pid>` with no agent name). That folder holds only the slot's account
  file, never a login file, and a real `plans` folder; every other entry is a link to its rendered profile, or to
  `~/.claude` without one, so a change there shows in the slot at once. A launch
  from inside a slot or master login folder links to `~/.claude`, never to that
  folder. `CLAUDE_SECURESTORAGE_CONFIG_DIR` points at the slot
  home, so the grant is never copied: every session on that login reads and
  writes one credential store, and a rotated refresh token never leaves a stale
  second copy behind. Two machines never hold the same renewal key; see
  [One renewer at a time](#one-renewer-at-a-time).
  Conversations are written into the linked folders. A slot folder copied by an
  older version is set aside beside the new one as `copy-<time>`, after its
  session files moved to the linked folders.
- **Refusal.** With no usable login the launch prints each login's reason and
  exits 3. It never falls back to a quota token or bare Claude.

The session gets `--settings {"forceLoginMethod":"claudeai"}` and the same
credential scrubbing and settings refusals as the master route.

### Setup

Store at least one login with `agentihooks claude login --master` (see
[Master claude ai login](#master-claude-ai-login)), then set the order in the
environment or an `$AGENTIHOOKS_HOME/*.env` file:

```bash
export AGENTIHOOKS_MASTER_LOGIN_ORDER=operator@example.com,second@example.com
agentihooks claude login --master --list
```

| Setting | Default | Effect on this route |
|---|---|---|
| `AGENTIHOOKS_MASTER_LOGIN_ORDER` | unset | Comma list of login emails. The first stored one is where a hive with no current slot starts, and the first entry is the primary login of the reserve; each is matched by its account name, so `Operator@Example.com` and `operatoratexample_com` name the same login. Unset starts at the lowest slot and keeps no reserve |
| `AGENTIHOOKS_PRIMARY_LOGIN_RESERVE_PCT` | `2` | Week left at or under which the first login in the order moves behind the others |
| `AGENTIHOOKS_MASTER_LOGIN_SLOTS` | `5` | Number of slots read for stored logins |
| `OPENBAO_URL`, `OPENBAO_TOKEN` | unset | When both are set, a slot whose home holds no login is offered from its OpenBao record |
| `AGENTIHOOKS_SLOT_SMOKE_NOTIFY` | unset | Address that gets one inbox item when the live smoke test goes red. Set it and the reinstall sweep runs that test after each new commit on the launch files and each new Claude Code version; unset, it never runs by itself |

The week usage comes from the same source as `--list`: the
router cache and the quota snapshots of sessions on that login.

### Launch output

A routed launch prints one line, then starts Claude:

```text
[agenti] account=operatoratexample_com route=claude-ai slot=1
```

`init-agent` reads the route report the launcher writes (`status=routed`,
`account=<name>`, `placement=forced`). Confirm the account inside the session
with `claude auth status --text`, which prints
`Login method: Claude account` for a claude ai login.

### Master launches

A Claude launch whose profile is `master` is a master, whatever its number, unless
its `--name` is a slave's. Any route it was given is rewritten to
`--route claude-ai`, and the route then takes the master path instead. It claims a stored slot through master login placement (see
[Master claude ai login](#master-claude-ai-login)): the primary reserve
applies, the 10% drain floor does not. It then runs the
`claude auth status --text` check and a live probe. When that login is
expired, the launch moves to the next stored login that passes. With none left
it refuses, forced starts included: it prints the bare reason with no account
prefix, or one of these, and exits 3:

- `no master claude ai login: run agentihooks claude login --master`
- `every stored master claude ai login is held by a live master (...)`, listing
  each slot as `<account> by <holder>`, `<account> drained` or
  `<account> reserved at <n>% of the week left`

Every other launch follows the rules above.

### Hives

On a hive (`AGENTIHOOKS_SLOT_HIVE` set) the launch also takes one of that
hive's account slots for the chosen login, as every routed launch does. A hive
with no free slot or a failed admission ends the launch with exit 3 and
`agentihooks: No account slot available` or `agentihooks: Account slot
admission failed`. The `[agenti] account=` line has already printed; the route
report is rewritten to `status=failed` with that reason. A swarm successor launched from a hive
spoke passes its saved account as `--route` only while that account has a free
worker seat, so a full saved account leaves the choice to the routing above;
see [saved account on a hive launch](../pillars/hives.md#saved-account-on-a-hive-launch).

### Refusal messages

| Message after `agentihooks:` | Cause | Fix |
|---|---|---|
| `no claude ai login is stored: run agentihooks claude login --master` | No slot holds a login and no OpenBao record has one | Run the command it names |
| `no usable claude ai login: <reasons>` | Every login was skipped; the reasons are joined with `; ` | Read each reason below |
| `<account>: native Claude login is expired or missing; renew the native Claude login` (a reason) | `claude auth status --text` did not report a Claude account | `agentihooks claude login --master --slot <n>` for that slot |
| `<account>: native Claude login could not be checked` (a reason) | `claude` was missing or the check took over 30 seconds | Check that `claude` is on `PATH` and starts |
| `<path> sets apiKeyHelper`, `<path> sets <names>`, `<path> sets forceLoginMethod <value>` | `/etc/claude-code/managed-settings.json`, the rendered profile's `settings.json`, or the project's `.claude/settings.json` or `.claude/settings.local.json` sets an `apiKeyHelper`, an `env` entry such as `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL` or a `CLAUDE_CODE_OAUTH_` variable, or a `forceLoginMethod` other than `claudeai` | Remove that setting from the named file; this check runs before any login is read |

Each refusal also writes `status=failed` with the message to the route report.

### Checks

```bash
agentihooks claude login --master --list
ls "$AGENTIHOOKS_HOME/claude-ai"
```

The first shows which slots hold a login, their accounts, the master holding
each and their usage. The second lists one home per standalone session name.
The hourly cleanup removes the home of an ended session once its conversations
are in the main folder; the login stays in its slot. Inside such a session
`python -m scripts.routing.login_folder_check` names every entry that is not
the one of the main folder, or of the launch's profile render, and exits 1; the
fresh session check `login-folder-current` reads the same.

A master session runs in such a folder too, so the command reads it the same
way. In a master that an older version started inside its login folder, a copy
of its profile render, the command compares that copy with the current render
of the profile: it names each entry whose text or name differs, or says that
the render is gone. The login, the account file, session state, skills the
account synced and `modelSettings` are not compared.

```bash
./scripts/claude_slot_smoke.sh                    # live, real sessions in a throwaway home
./scripts/claude_slot_smoke.sh --code ~/checkout  # the same against another checkout
```

The smoke test needs one stored login, two for the account step, and takes about
twenty seconds of the smallest model. It checks that a slot session reads the
main folder, that a restart from inside the slot and a quick engineer of a slot
master do too, that settings saved in a slot land in the main folder, that an
old copied folder is set aside with its conversation resumable, and that a
master launch reads the main folder through a folder of its own and leaves its
login folder as it found it. It reaches the
login through a link and never writes to `~/.claude`. Exit 0 is green, 1 red, 2
could not run.

## Codex login

```bash
agentihooks codex login developer@example.com
```

`agentihooks codex login <slug> [--device-auth] [--openbao | --no-openbao]`
runs the browser login, or device login with `--device-auth`, in a temporary
`CODEX_HOME` and moves the finished login to `~/.agentihooks/codex/<slug>`. It selects Codex's file credential
store, which saves the token pair in `auth.json`. A successful login writes
`AH_CX_TOKEN_<slug>` and enables `AGENTIHOOKS_AICODE_TOKEN_REFRESH` in the managed
shell block. A failed login does not update that block or OpenBao.

The forms `agentihooks codex login` without a slug, `login status`, `login help`,
and `login --<flag>` pass through to native Codex login instead of registering
a routed account, except for the slot flags below.

### Codex login slots

A Codex slot is a numbered place that holds the saved login of one account, as
the claude ai slots do. There are five, or as many as
`AGENTIHOOKS_CODEX_LOGIN_SLOTS` says.

```bash
agentihooks codex login --slot 2     # sign in to slot 2, again when it holds a login
agentihooks codex login developer@example.com   # the slot of that account, else the first empty one
agentihooks codex login --list
agentihooks codex login --remove 2
agentihooks codex --slot 2           # start on that login only
```

- **First move.** The first command that needs the slots moves the accounts that
  are signed in already into them, most week left first, with no new sign in.
  After that a slot changes only by a login, a remove or a logout.
- **Sign in.** Codex signs in to a folder of its own, and the result replaces the
  saved login only once it is complete. A sign in that fails, or that was for
  another account than the slot holds, leaves the slot as it was. `--device-auth`
  and the OpenBao flags work with a slot too.
- **Start.** `--slot N` starts on that login whatever quota it has left. An empty,
  expired or unknown slot refuses with its reason and starts nothing else. A
  login that ends within three days warns. A swarm worker still stops at the
  [worker line](../pillars/load-balancing.md#the-worker-line).
- **Remove.** `--remove N` empties a slot nobody uses. The account stays in the
  pool; [`codex logout`](#codex-logout) removes it there too and empties its slot.
- **One renewer.** `~/.agentihooks/codex-slots.json` names the account of each
  slot. The login itself stays in the one folder `codex login` keeps for the
  account, with its copy in OpenBao. A session on a slot gets the access token
  and never the renewal key, so `agentihooks codex refresh` stays its only
  renewer. A sign in waits for a refresh that is running. Where another machine
  renews the account, a slot whose saved token ended reads the newer one from
  OpenBao.
- **Conversations.** A slot changes the login and not the Codex home, so
  `codex resume` finds the same conversations from every slot.

## Codex logout

```bash
agentihooks codex logout developer@example.com
```

`agentihooks codex logout <slug> [--openbao | --no-openbao]` removes one Codex
account from every place login registered it: the `AH_CX_TOKEN_<slug>` and
`AH_CX_REFRESH_<slug>` keys of the OpenBao Codex record, the account's
`CODEX_HOME` at `~/.agentihooks/codex/<slug>`, and its export in the managed
shell block. It also removes the unnormalised name a login replaced. OpenBao
runs first with check-and-set, keeping every other account; a failed write
leaves the local registration in place so the command can be repeated. The
OpenBao choice follows the same flags and prompts as login. Other shells keep
the variable until `unset AH_CX_TOKEN_<slug>` or a new shell.

`agentihooks codex logout` without a slug, `logout status`, `logout help` and
`logout --<flag>` pass through to native Codex.

## Duplicate Codex accounts

Two `AH_CX_TOKEN_` names whose tokens carry the same ChatGPT account id are one
account. The router keeps one routed name for it: the slug of the email in the
token's profile claim, else a slug shaped like an email (`<user>at<domain>`),
else the first name in sort order. The other names are reported by
`agentihooks codex` as the same account and are left out of routing, the hive
slots and quota readings the Swarm page Hives table shows, and the swarm quota
table. Remove a duplicate with `agentihooks codex logout <slug>`.

## Managed shell token block

The login commands maintain a block between these marker names:

```text
# ===AGENTIHOOKS-AICODING-TOKENS===
# ===AGENTIHOOKS-AICODING-TOKENS-END===
```

It lives in `~/.zshrc` on macOS and `~/.bashrc` elsewhere. Writes replace matching
exports, add missing exports, preserve unrelated lines and the file mode, and
replace the file atomically. Follow the login's instruction to source that file
in your own shell. Do not print or read the credential file into an agent tool.

The swarm tick, controller, and launcher read account exports from this block
without sourcing the shell file. A block entry overrides an environment entry
of the same name; accounts present only in the environment remain available.

## OpenBao paths and keys

Both logins support `--openbao` to store without a confirmation prompt and
`--no-openbao` to skip storage. Without either flag, a terminal prompts; a
noninteractive invocation skips this step. `OPENBAO_URL` and `OPENBAO_TOKEN`
configure access. An interactive prompt can also accept credentials for that
write only, without persisting those connection credentials.

| Account | KV v2 path on the `secret` mount | Key names |
|---|---|---|
| Claude | `secret/agentihooks/claude-creds` | `AH_CC_TOKEN_<slug>` |
| Codex | `secret/agentihooks/codex-creds` | `AH_CX_TOKEN_<slug>`, `AH_CX_REFRESH_<slug>` |

`AGENTIHOOKS_CODEX_CREDS_PATH` overrides the Codex path relative to the mount;
its default is `agentihooks/codex-creds`. Writes merge account keys with
check-and-set so other accounts remain intact. The Codex refresh key is stored
when the login returns a refresh token. Reports name keys and counts only.
`agentihooks accounts env` reads the credential stores; its exports contain
credentials, so consume them in the intended process rather than displaying them.

OpenBao storage happens after the local shell block is written. A refused or
failed OpenBao write exits nonzero while the local login remains saved.

## One refresh authority

Designate exactly one machine to refresh each Codex account. Codex refresh tokens
rotate on use, so two independent refreshers can invalidate each other's state.
`AGENTIHOOKS_AICODE_TOKEN_REFRESH` defaults to `false`; only `true` enables
`agentihooks codex refresh` and the session-start refresh kick. Codex login sets
it on the login machine. Keep it disabled on other consumers of that account.

`AGENTIHOOKS_AICODE_TOKEN_STORE` selects the refresher's storage:

| Setting | Read and write behavior |
|---|---|
| `local` (default) | Reads local Codex `auth.json` files; saves the new pair locally, updates the shell block, and writes OpenBao when configured. |
| `openbao` | Reads `AH_CX_REFRESH_<slug>` keys and writes rotated pairs to OpenBao; requires `OPENBAO_URL` and `OPENBAO_TOKEN`. Updates the shell block only if it exists, without changing `auth.json`. |

The OpenBao store retains a rotated pair in a private local recovery file if its
remote write fails, then retries persistence on the next run. A refused grant
after a lost rotation response requires a fresh Codex login.

A login that expired more than seven days ago is signed out by the same run, as
`agentihooks codex logout` does it, once its renewal is refused with status 400
or 401 or nothing can renew it, and the run prints a line that says so. An
unreachable login server, a forced renewal, a newer copy under any spelling of the
name or a renewal key in OpenBao that nobody tried removes
nothing. A machine that is not the refresh authority removes only its own
copies, when it looks for newer logins in OpenBao.

A machine without the right to refresh takes a renewed pair over from OpenBao
within 15 minutes of a session start or a round of its hive, while its own copy
is still alive, so no used refresh key stays in its login folder. It never
replaces a copy that is as new or newer.

See [Load Balancing](../pillars/load-balancing.md#refreshing-tokens) for refresh
cadence and recovery details, and [Configuration](configuration.md) for the
complete environment variable reference.
