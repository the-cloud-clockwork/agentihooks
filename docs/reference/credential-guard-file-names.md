---
title: Credential file names in commands
parent: Reference
nav_order: 78
---

# Credential file names in commands

The credential guard refuses a command that reads a dotenv file, a shell
startup or history file, or a credential store. To decide, it looks for
credential file names in the command. A name counts only when it ends where a
file name ends: a letter, digit, underscore or hyphen right after it means it
is part of a longer word. So the guard refuses
`python3 -c "print(open('auth.env').read())"`, while
`python3 -c "auth.env_text(record)"` runs, because `env_text` is a Python
attribute, not the `auth.env` file.

The guard runs at `PreToolUse` on every install target (Claude Code, Codex and
Copilot CLI). This page covers how it matches file names in `Bash` commands.
[Process environment reads](credential-guard-proc-environ.md) covers files
under `/proc`.

## Credential file names

| Kind | Names |
|---|---|
| Dotenv | `.env`, `.env.<suffix>` such as `.env.local` or `.env.production-local`, and `<name>.env` such as `stack.env` or `auth.env` |
| Shell startup and history | `.bashrc`, `.bash_profile`, `.bash_login`, `.profile`, `.zshrc`, `.zprofile`, `.zshenv`, `.bash_history`, `.zsh_history` |
| Credential store | `.netrc`, `.npmrc`, `.pypirc`, `.git-credentials`, `.pgpass`, `launch-grant`, `.aws/credentials` |

A name ending in `.example`, `.sample`, `.template`, `.dist` or `.tpl` is a
template: `.env.example` stays readable.

## Where the guard looks for names

- **Operands and redirects.** A reader such as `cat`, `head` or `grep` that
  takes a credential file as an operand, an option value or a `<` redirect
  target is refused: `cat auth.env`. The last part of each operand must be a
  credential file name; `cat auth.env_text` passes.
- **Interpreter one-liners.** For `python`, `python2`, `python3`, `node`,
  `ruby`, `perl`, `php`, `sh`, `bash`, `zsh` and `dash`, the guard first checks
  the operands, then searches the whole command text for credential file names.
  The boundary rule applies to that search: a name followed by a letter, digit,
  underscore or hyphen is skipped.
- **Internal errors.** When the guard itself fails, the hook refuses the call
  if the tool input contains a credential file name under the same rule, and
  lets it through otherwise.

## Searches over a folder

A content search can open a credential file no word of the command names. The
guard keeps the lines of such a file out of the output in two ways.

- **The search is narrowed.** On Claude Code in bypass mode the guard adds
  excludes to the call, after the caller's own filters, and the search runs. It
  does so for the Grep tool, `grep` with a recursive flag, a folder or a shell
  glob, `rg`, `git grep`, and `grep` fed by `find` or `xargs`.
- **The search is refused.** Everywhere else, and for `ag`, `ack` and an `rg`
  over files a shell glob or `xargs` names, the guard scans the folder. It
  refuses the search when a credential file is there that the caller's own
  filters let in, or when the folder holds too many files to scan. The refusal
  names the excludes for each tool, and a search that carries them passes.

A narrowed search also leaves out templates named `.env.<suffix>`, such as
`.env.example`; search or read those by path. Searches that print only file
names or counts run unchanged, and so does the Glob tool.

Two cases stay open. Where the call can not be changed, a search of a file held
in a shell variable, such as `grep X "$f"` in a loop, runs unchecked. A narrowed
shell search does not leave out `.aws/credentials`, because `grep` excludes by file
name alone and ordinary files are named `credentials` too.

### Searches on another machine

The guard cannot scan a container, a pod or a host behind `ssh`. A recursive
search there passes only when the command itself keeps every credential file out;
otherwise it is refused. This covers `docker`, `podman`, `nerdctl` and
`docker compose` with `exec` or `run`, `kubectl exec`, `oc exec` and `ssh`, also
when the search sits in a quoted command, a `sh -c` script, a heredoc, `find
-exec` or `xargs`.

The small `grep` of many containers knows no exclude option, so name the kind of
file with `find`:

```bash
docker exec web find /app -type f -name '*.py' -exec grep -n timeout {} +
kubectl exec pod -- grep -rn --include='*.py' timeout /app
```

The second form needs a full `grep`. Searches of files you name that hold no
credentials, searches that print only names or counts, `kubectl logs`, and a remote
read piped into a local `grep` run unchanged.

The names it asks for are the dotenv and credential store names. Shell startup and
history files on the other machine are not among them.

### Reads on another machine

A plain read of a credential file there is refused with or without quotes around
the remote command, also after a `cd`, in a second shell's script or in a heredoc:

```bash
ssh host 'cd /srv/app && cat .env'            # refused
docker exec web sh -c 'cat /srv/app/.env'     # refused
ssh host 'cat /srv/app/.env.example'          # passes
```

A command held in a shell variable, such as `ssh host "$COMMAND"`, cannot be read
and passes.

### Reads behind a launcher, in an if or in brackets

A plain read is refused with the same text wherever the shell really starts it:
behind `timeout`, `nohup`, `nice`, `stdbuf`, `setsid`, `time`, `exec`, `command`,
`env`, `sudo`, `doas`, `busybox` or `xargs`, in the condition or a branch of an
`if` or a loop, and in round or curly brackets:

```bash
timeout 5 cat .env                              # refused
if test -f .env; then cat .env; fi              # refused
(cd /srv/app && cat .env)                       # refused
timeout 5 cat .env.example                      # passes
if test -f .env; then echo yes; fi              # passes
```

A read in an arm of a `case`, in a function body, behind a single `&`, behind a
redirect that stands before the command, in the one string `env -S` splits, or
behind a launcher not named here is not recognised and passes.

The excludes name the shell startup and history files too. Measured on
Claude Code 2.1.355 and 2.1.358, such an exclude opens no prompt. Claude Code
2.1.259 asks for a yes when a `Read` deny rule covers one of these names, so do
not add such a rule on a version that old.

## What is refused

```bash
python3 -c "print(open('auth.env').read())"
python3 -c "auth.env_text(open('/app/auth.env').read())"
python3 -c "print(open('/app/.env.production-local').read())"
python3 -c "print(open('.env').read())"
python3 -c "print(open('stack.env').read())"
python3 -c "print(open('/home/user/.bashrc').read())"
python3 -c "print(open('/home/user/.netrc').read())"
cat auth.env
```

The second command calls `env_text`, and it also opens `/app/auth.env`; the
helper call does not hide the real read.

## What passes

Code that only names an attribute, function or variable containing a
credential file name:

```bash
python3 -c "auth.env_text(record)"
python3 -c "print(auth.env_name)"
python3 -c "print(auth.netrc_path)"
python3 -c "print(cfg.bashrc_lines)"
node -e "load(cfg.env_file)"
cat auth.env_text
python3 -c "print(open('.env.example').read())"
```

A name that passes this check is not a promise that the command reads no
secret. Use names, counts and variable references as shown in the refusal
message, not values.

## The refusal

A refused command stops with exit code 2 and emits the
`agentihooks.guardrail.credential_read_blocked` telemetry event. The first line
names the matched path or operand; when the operand is a whole one-liner, the
line repeats it:

```text
BLOCKED: reading auth.env via shell.
BLOCKED: reading print(open('/app/.env.production-local').read()) via shell.
```

The lines after it explain why reading the file exposes its values. For a dotenv
file that exists, they list its key names, never its values, then a leak free
alternative for that kind of file.

## Configuration

`CREDENTIAL_GUARD_ENABLED` is the only switch, read from the environment or
`~/.agentihooks/.env`, and defaults to `true`. Turning it off turns off every
credential guard refusal; the boundary rule has no setting of its own:

```bash
# ~/.agentihooks/.env
CREDENTIAL_GUARD_ENABLED=true
```

Bypass mode (`disable controls`) does not lift the refusal; credential values
in the transcript are a hard floor.

## Troubleshooting

- **An attribute or function call is refused.** Check what follows the
  credential file name in the command. `auth.env(record)` and `x = auth.env`
  are refused, because a bracket or the end of the text ends the name. Rename
  the attribute, or write the code to a file with the editor tool and run the
  file by path.
- **The refusal names the whole one-liner.** The operand check matched before
  the text search. The file it names is in the path's last part, after the
  last `/`.
- **A real read passed.** Check that `CREDENTIAL_GUARD_ENABLED` is unset or
  `true`. If it is, the command hides the file name in a way the text check
  does not see; report the exact command so a test can cover it.

## Source

Delivered by pull request
[#5467](https://github.com/the-cloud-clockwork/agentihooks/pull/5467) after the
guard refused an OpenBao repair of a worker hive member: it read the call
`auth.env_text(record)` as a read of the dotenv file `auth.env`. The boundary
sits at the end of `SENSITIVE_FRAGMENT` in the credential guard, which the
interpreter text search and the internal error check both use. Tests: the
`python calls env helper`, `python references env attribute`,
`python references credential attribute` and `python reads ...` cases in
`tests/test_credential_guard.py`.
