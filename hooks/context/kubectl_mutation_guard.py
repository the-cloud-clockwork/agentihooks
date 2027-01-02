"""kubectl_mutation_guard.py — block live-system manifest/behavior mutation at the tool boundary.

Doctrine: code is the source of truth. **Behavior** changes — anything that
modifies a manifest, container image, env var, command, replica selector, or
HPA — go through code → commit → push → CI → deploy. **Operational
lifecycle** actions — restarting pods, scaling for capacity, draining nodes,
labelling for ops, ad-hoc debug pods — are allowed because they are
troubleshooting, not feature work.

Blocked, because they encode behavior into the live cluster without git: kubectl edit,
patch, set, autoscale, cp INTO pod and exec writes; helm install, upgrade and rollback
outside CI; argocd app sync --local; ssh edits, scp INTO host and docker exec writes.
Lifecycle ops (rollout restart, scale, drain, cordon, taint, debug, annotate, label,
create, apply -f, delete) stay allowed for troubleshooting without ceremony.

Bypass mode (``disable controls``) unlocks this guard per CI Manifesto §2; the HARD FLOOR
is enforced elsewhere. KUBECTL_MUTATION_GUARD_EXEC_ALLOW lists comma-separated
`namespace/pod-glob` entries whose `kubectl exec` / `kubectl cp` target is let through.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
import sys
from importlib import import_module
from typing import Any, Optional

_RE_FLAGS = re.IGNORECASE | re.DOTALL

_WHOLE_CMD_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    (
        re.compile(r"\bkubectl\s+(?:[^\n;|&]*?\s)?edit\b", _RE_FLAGS),
        "kubectl-edit",
        "kubectl edit (in-place manifest edit — change the manifest in code, push, let CI/ArgoCD apply)",
    ),
    (
        re.compile(r"\bkubectl\s+(?:[^\n;|&]*?\s)?patch\b", _RE_FLAGS),
        "kubectl-patch",
        "kubectl patch (in-place manifest patch — change the manifest in code, push, let CI/ArgoCD apply)",
    ),
    (
        re.compile(
            r"\bkubectl\s+(?:[^\n;|&]*?\s)?set\s+(?:env|image|resources?|serviceaccount|selector|subject)\b", _RE_FLAGS
        ),
        "kubectl-set",
        "kubectl set <env|image|resources|...> (field mutation — put it in the manifest)",
    ),
    (
        re.compile(r"\bkubectl\s+(?:[^\n;|&]*?\s)?autoscale\b", _RE_FLAGS),
        "kubectl-autoscale",
        "kubectl autoscale (HPA is a behavior config — put it in the chart)",
    ),
    (
        re.compile(r"\bargocd\s+app\s+sync\b[^\n;|&]*?--local\b", _RE_FLAGS),
        "argocd-sync-local",
        "argocd app sync --local (bypasses git as source of truth)",
    ),
]


_KUBECTL_EXEC_RE = re.compile(
    r"(?:^|[;&|]\s*|\n\s*|`|\$\(\s*)"
    r"\bkubectl\s+(?:[^\n;|&]*?\s)?exec\b([^\n;|&]*?)--\s+(.+?)(?=\s*(?:[;|&\n]|$))",
    _RE_FLAGS,
)

_EXEC_MUTATION_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"^\s*tee\b", _RE_FLAGS), "exec-tee", "kubectl exec ... -- tee (writes a file inside the pod)"),
    (
        re.compile(r"^\s*sed\s+-i\b", _RE_FLAGS),
        "exec-sed-i",
        "kubectl exec ... -- sed -i (edits a file inside the pod)",
    ),
    (
        re.compile(r"^\s*(?:vi|vim|nano|emacs)\b", _RE_FLAGS),
        "exec-editor",
        "kubectl exec ... -- vi/vim/nano/emacs (interactive file edit inside the pod)",
    ),
    (
        re.compile(
            r"^\s*(?:apt(?:-get)?|pip3?|npm|yarn|cargo|gem|apk|brew|dnf|yum|pacman)\s+(?:install|add|-S|-Sy)\b",
            _RE_FLAGS,
        ),
        "exec-pkg-install",
        "kubectl exec ... -- <pkg-mgr> install (in-pod install — bake it into the image)",
    ),
    (
        re.compile(r"^\s*(?:rm|mv|cp)\s+(?:-[a-zA-Z]+\s+)*['\"]?/(?:etc|var|opt|srv|usr|root|home|tmp)\b", _RE_FLAGS),
        "exec-fs-mutate",
        "kubectl exec ... -- rm/mv/cp on filesystem paths (live mutation)",
    ),
    (
        re.compile(r"^\s*(?:sh|bash|ash|zsh|dash)\s+-c\s+['\"]", _RE_FLAGS),
        "exec-shell-c",
        None,
    ),
]

_INNER_SHELL_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r">\s*['\"]?(?:/|\$|~)", _RE_FLAGS), "redirect-to-fs-path"),
    (re.compile(r">>\s*['\"]?(?:/|\$|~)", _RE_FLAGS), "append-to-fs-path"),
    (re.compile(r"<<\s*['\"]?[A-Z_]+", _RE_FLAGS), "heredoc-to-file"),
    (re.compile(r"\btee\b", _RE_FLAGS), "tee"),
    (re.compile(r"\bsed\s+-i\b", _RE_FLAGS), "sed-i"),
    (
        re.compile(
            r"\b(?:apt(?:-get)?|pip3?|npm|yarn|cargo|gem|apk|brew|dnf|yum|pacman)\s+(?:install|add|-S|-Sy)\b", _RE_FLAGS
        ),
        "pkg-install",
    ),
    (re.compile(r"\brm\s+-r?f?\b", _RE_FLAGS), "rm-rf"),
    (re.compile(r"\bsystemctl\s+(?:start|stop|restart|reload|enable|disable)\b", _RE_FLAGS), "systemctl-mutate"),
]


_KUBECTL_CP_RE = re.compile(
    r"(?:^|[;&|]\s*|\n\s*|`|\$\(\s*)"
    r"\bkubectl\s+(?:[^\n;|&]*?\s)?cp\b([^\n;|&]*)",
    _RE_FLAGS,
)


def _check_kubectl_cp_into_pod(cmd_args: str) -> bool:
    """Return True if `kubectl cp` is copying INTO a pod (local → pod:path).

    Direction is determined by the order of two positional args:
      - Each arg is either `path` (local) or `[ns/]pod:path` (remote).
      - `kubectl cp <local> <pod>:<path>` — INTO pod (forbidden).
      - `kubectl cp <pod>:<path> <local>` — OUT of pod (allowed).
    An unparseable command counts as INTO a pod and is blocked.
    """
    try:
        tokens = shlex.split(cmd_args.strip())
    except ValueError:
        return True
    positional = [t for t in tokens if not t.startswith("-")]
    if len(positional) < 2:
        return False
    src, dst = positional[0], positional[1]
    src_is_pod = ":" in src and not src.startswith("/") and not src.startswith(".")
    dst_is_pod = ":" in dst and not dst.startswith("/") and not dst.startswith(".")
    return (not src_is_pod) and dst_is_pod


_CMD_POSITION_PREFIX = r"(?:^|[;&|]\s*|\n\s*|`|\$\(\s*)"

_SSH_RE = re.compile(
    _CMD_POSITION_PREFIX + r"\bssh\s+(?:-[a-zA-Z0-9_-]+(?:[=\s]+[^\s]+)?\s+)*[^\s]+\s+(.+)",
    _RE_FLAGS,
)

_SSH_WRITE_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\bsed\s+-i\b", _RE_FLAGS), "ssh-sed-i"),
    (re.compile(r"\b(?:vi|vim|nano|emacs)\s+['\"]?/", _RE_FLAGS), "ssh-editor"),
    (re.compile(r">\s*['\"]?(?:/etc|/var|/opt|/srv|/usr|/root|/home|~)", _RE_FLAGS), "ssh-redirect"),
    (re.compile(r">>\s*['\"]?(?:/etc|/var|/opt|/srv|/usr|/root|/home|~)", _RE_FLAGS), "ssh-append"),
    (re.compile(r"<<\s*['\"]?[A-Z_]+", _RE_FLAGS), "ssh-heredoc"),
    (re.compile(r"\|\s*tee\s+['\"]?/", _RE_FLAGS), "ssh-pipe-tee"),
    (re.compile(r"\btee\s+['\"]?/", _RE_FLAGS), "ssh-tee"),
    (re.compile(r"\bsystemctl\s+(?:start|stop|restart|reload|enable|disable)\b", _RE_FLAGS), "ssh-systemctl-mutate"),
    (re.compile(r"\b(?:apt(?:-get)?|pip3?|npm|yarn|apk|gem)\s+(?:install|add)\b", _RE_FLAGS), "ssh-pkg-install"),
    (re.compile(r"\bdocker\s+exec\b", _RE_FLAGS), "ssh-docker-exec"),
    (
        re.compile(
            r"\bkubectl\s+(?:edit|patch|set\s+(?:env|image|resources?|serviceaccount|selector|subject)|autoscale)\b",
            _RE_FLAGS,
        ),
        "ssh-kubectl-mutate",
    ),
]

_SCP_RE = re.compile(
    r"(?:^|[;&|]\s*|\n\s*|`|\$\(\s*)\bscp\s+(.+)",
    _RE_FLAGS,
)


def _check_scp_into_host(cmd_args: str) -> bool:
    """Return True if `scp` is copying INTO a remote host (local → host:path)."""
    try:
        tokens = shlex.split(cmd_args.strip())
    except ValueError:
        return True
    positional = [t for t in tokens if not t.startswith("-")]
    if len(positional) < 2:
        return False
    dst = positional[-1]
    if ":" not in dst:
        return False
    host_part, _, _ = dst.partition(":")
    if not host_part or host_part.startswith("/") or host_part.startswith("."):
        return False
    for src in positional[:-1]:
        if ":" not in src or src.startswith("/") or src.startswith("."):
            return True
    return False


_DOCKER_EXEC_RE = re.compile(
    r"(?:^|[;&|]\s*|\n\s*|`|\$\(\s*)"
    r"\bdocker\s+(?:[^\n;|&]*?\s)?exec\b([^\n;|&]+)",
    _RE_FLAGS,
)

_DOCKER_EXEC_MUTATION_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\btee\b", _RE_FLAGS), "docker-exec-tee"),
    (re.compile(r"\bsed\s+-i\b", _RE_FLAGS), "docker-exec-sed-i"),
    (
        re.compile(
            r"\b(?:apt(?:-get)?|pip3?|npm|yarn|cargo|gem|apk|brew|dnf|yum|pacman)\s+(?:install|add|-S|-Sy)\b", _RE_FLAGS
        ),
        "docker-exec-pkg-install",
    ),
    (
        re.compile(
            r"(?:sh|bash|ash|zsh|dash)\s+-c\s+['\"][^'\"]*?(?:>\s*['\"]?(?:/|\$|~)|>>\s*['\"]?(?:/|\$|~)|\btee\b|\bsed\s+-i\b|<<\s*['\"]?[A-Z_]+)",
            _RE_FLAGS,
        ),
        "docker-exec-shell-write",
    ),
    (re.compile(r">\s*['\"]?(?:/|\$|~)", _RE_FLAGS), "docker-exec-redirect"),
    (re.compile(r">>\s*['\"]?(?:/|\$|~)", _RE_FLAGS), "docker-exec-append"),
]


_last_violation: Optional[str] = None


def _violation(rule: str, description: str) -> str:
    """Format a structured rejection message."""
    msg = (
        "BLOCKED by kubectl_mutation_guard: live-system state mutation forbidden.\n"
        f"  Rule:        {rule}\n"
        f"  Reason:      {description}\n"
        "  Doctrine:    CI Manifesto §2 + rules/code-is-source.md\n"
        "  Action:      change the source code, commit, push to dev, let CI deploy."
    )
    return msg


def _strip_quoted_strings(cmd: str) -> str:
    """Replace content inside matched single/double quotes with empty quotes,
    and elide heredoc bodies. Used to suppress text mentions inside quoted
    arguments (e.g. `git commit -m "kubectl edit ..."` is a message, not a
    kubectl invocation) for whole-command pattern matching.

    Preserves the structural shape of the outer command so command-position
    detection still works. Context-aware checks (SSH wrapper detection,
    kubectl-exec-after-dash, kubectl cp direction, scp direction, docker
    exec) continue to run on the un-stripped command since those checks
    intentionally inspect inside their respective scopes.
    """
    out: list[str] = []
    i = 0
    n = len(cmd)
    while i < n:
        c = cmd[i]
        if c in ("'", '"'):
            quote = c
            out.append(quote)
            i += 1
            while i < n and cmd[i] != quote:
                if cmd[i] == "\\" and quote == '"' and i + 1 < n:
                    i += 2
                    continue
                i += 1
            if i < n:
                out.append(quote)
                i += 1
        else:
            out.append(c)
            i += 1

    cleaned = "".join(out)
    cleaned = re.sub(
        r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n\s*\1\s*(?:\n|$)",
        "<<HEREDOC_STRIPPED\n",
        cleaned,
        flags=re.DOTALL | re.MULTILINE,
    )
    return cleaned


_OTEL_KUBECTL_MUTATION = "agentihooks.guardrail.kubectl_mutation_detected"


def _exec_allowlist_entries() -> list[str]:
    """Parse KUBECTL_MUTATION_GUARD_EXEC_ALLOW: comma-separated `namespace/pod-glob` entries."""
    raw = os.environ.get("KUBECTL_MUTATION_GUARD_EXEC_ALLOW")
    if not raw:
        return []
    entries = (entry.strip() for entry in raw.split(","))
    return [entry for entry in entries if "/" in entry]


def _target_allowlisted(namespace: Optional[str], pod: Optional[str]) -> bool:
    """True when `namespace/pod` matches an entry in KUBECTL_MUTATION_GUARD_EXEC_ALLOW."""
    if not pod:
        return False
    candidate = f"{namespace or ''}/{pod}"
    return any(fnmatch.fnmatch(candidate, entry) for entry in _exec_allowlist_entries())


_VALUE_FLAGS = ("-n", "--namespace", "-c", "--container")
_BOOL_FLAGS = ("-i", "-t", "-it", "-ti", "--stdin", "--tty", "-q", "--quiet", "--no-preserve")


def _kubectl_positionals(args: str) -> tuple[Optional[str], list[str]]:
    """Split kubectl arguments into the namespace flag value and the positional arguments.

    Any other flag may take the next token as its value, so an unknown flag returns no
    namespace and no positionals and nothing is allowlisted.
    """
    try:
        tokens = shlex.split(args)
    except ValueError:
        return None, []
    namespace: Optional[str] = None
    positional: list[str] = []
    remaining = iter(tokens)
    for tok in remaining:
        flag, sep, value = tok.partition("=")
        if flag in _VALUE_FLAGS:
            value = value if sep else next(remaining, "")
            if flag in ("-n", "--namespace"):
                namespace = value
        elif not tok.startswith("-"):
            positional.append(tok)
        elif not sep and tok not in _BOOL_FLAGS:
            return None, []
    return namespace, positional


def _parse_kubectl_target(args: str) -> tuple[Optional[str], Optional[str]]:
    """Extract (namespace, pod) from the flags+target text before `--` in a kubectl exec command."""
    namespace, positional = _kubectl_positionals(args)
    if not positional:
        return namespace, None
    return namespace, positional[0].rpartition("/")[2]


def _cp_dest_target(cmd_args: str) -> tuple[Optional[str], Optional[str]]:
    """Extract (namespace, pod) of the destination side of a `kubectl cp` INTO a pod."""
    namespace, positional = _kubectl_positionals(cmd_args)
    if len(positional) < 2:
        return namespace, None
    remote = positional[1].partition(":")[0]
    dest_namespace, _, pod = remote.rpartition("/")
    return dest_namespace or namespace, pod


def _violation_or_allow(rule: str, description: str, namespace: Optional[str], pod: Optional[str]) -> Optional[str]:
    """Return the violation message, unless the target pod is allowlisted (then log and allow)."""
    if _target_allowlisted(namespace, pod):
        from hooks.observability import otel

        otel.emit_event(
            _OTEL_KUBECTL_MUTATION,
            {"rule": rule, "namespace": namespace or "", "pod": pod, "action": "allow", "allowlisted": True},
        )
        return None
    return _violation(rule, description)


def _exec_violation(target_args: str, after_dash: str) -> Optional[str]:
    """Return the violation for one `kubectl exec` segment, or None when it is safe or its pod is allowlisted."""
    namespace, pod = _parse_kubectl_target(target_args)
    for pattern, rule, description in _EXEC_MUTATION_PATTERNS:
        if not pattern.search(after_dash):
            continue
        if rule != "exec-shell-c":
            return _violation_or_allow(rule, description, namespace, pod)
        for inner_pat, inner_rule in _INNER_SHELL_PATTERNS:
            if inner_pat.search(after_dash):
                return _violation_or_allow(
                    f"exec-shell-c:{inner_rule}",
                    f"kubectl exec ... -- sh/bash -c with mutation pattern ({inner_rule})",
                    namespace,
                    pod,
                )
    return None


def _controls_disabled(session_id: str) -> bool:
    """True when the operator has disabled controls for this session (bypass mode)."""
    try:
        from hooks.context.controls_toggle import is_controls_disabled

        return is_controls_disabled(session_id)
    except Exception:
        return False


SERVICE_POD_PROGRAM = "service-pod-program"
_SERVICE_NAMESPACES = ("agentihooks-swarm", "agentihooks")
_SERVICE_POD_PREFIX = "agentihooks-swarm-"
_EXEC_VALUE_FLAGS = (*_VALUE_FLAGS, "--context", "--kubeconfig", "--cluster", "--user", "--request-timeout")
_PROGRAM = re.compile(r"python[\d.]*|(?:ba|da|a|z|k)?sh|.+\.(?:py|sh)")


def _exec_target(words: list[str]) -> Optional[tuple[str, str]]:
    """Return the namespace, empty when none is named, and the pod of the kubectl words before `--`; None when they
    are not an exec."""
    namespace = ""
    positional: list[str] = []
    remaining = iter(words)
    for word in remaining:
        flag, sep, value = word.partition("=")
        if flag in _EXEC_VALUE_FLAGS:
            value = value if sep else next(remaining, "")
            namespace = value if flag in ("-n", "--namespace") else namespace
        elif not word.startswith("-"):
            positional.append(word)
    if len(positional) < 2 or positional[0] != "exec":
        return None
    return namespace, positional[1].rpartition("/")[2]


def _in_service(namespace: str, pod: str) -> bool:
    return namespace in _SERVICE_NAMESPACES if namespace else pod.startswith(_SERVICE_POD_PREFIX)


def _service_pod_programs(command: str) -> list[tuple[str, str, str]]:
    """Return each (namespace, pod, program) of a Python or shell program the command starts through kubectl exec in
    a pod of the swarm's services, once each; none for a command the shell parser cannot read."""
    from hooks.context.shell_commands import commands

    if "kubectl" not in command:
        return []
    found: dict[tuple[str, str, str], None] = {}
    try:
        for tokens in commands(command):
            if os.path.basename(tokens[0]) != "kubectl" or "--" not in tokens:
                continue
            end = tokens.index("--")
            target = _exec_target(tokens[1:end])
            if target is None or not _in_service(*target):
                continue
            for inner in commands(shlex.join(tokens[end + 1 :])):
                program = os.path.basename(inner[0])
                if _PROGRAM.fullmatch(program):
                    found[(*target, program)] = None
    except ValueError:
        return []
    return list(found)


def _log_service_pod_programs(command: str, session_id: str, tool: str) -> None:
    """Leave one event for each program started in a service pod and, in a swarm session, one observe row in the
    swarm's gate log. Log only: the call always runs."""
    programs = _service_pod_programs(command)
    if not programs:
        return
    from hooks.observability import otel
    from scripts.gates.base import Who

    log: Any = import_module("scripts.gates.log")
    slug = os.environ.get("AGENTIHOOKS_SWARM")
    who = Who(name=os.environ.get("AGENTIHOOKS_AGENT_NAME", ""), task=os.environ.get("AGENTIHOOKS_SWARM_TASK", ""))
    for namespace, pod, program in programs:
        reason = (
            f"{program} started through kubectl exec in {namespace or 'the current namespace'}/{pod}, inside the "
            "memory limit of that service; run it in a separate pod or job with its own memory limit"
        )
        otel.emit_event(
            _OTEL_KUBECTL_MUTATION,
            {
                "session.id": session_id,
                "rule": SERVICE_POD_PROGRAM,
                "namespace": namespace,
                "pod": pod,
                "program": program,
                "action": "observe",
                "reason": reason,
            },
        )
        if not slug:
            continue
        try:
            log.append(slug, log.Row.of(SERVICE_POD_PROGRAM, "observe", who, tool, reason))
        except OSError as error:
            print(f"service pod program not logged: {error}", file=sys.stderr)


def _remote_scripts(command: str) -> list[str]:
    import tree_sitter_bash
    from tree_sitter import Language, Parser

    from hooks.context.credential_guard import (
        HEREDOC,
        Context,
        remote_command,
        runs_input_script,
        shell_nodes,
        started_command,
    )

    root = Parser(Language(tree_sitter_bash.language())).parse(command.encode("utf-8", "surrogatepass")).root_node
    scripts: list[str] = []
    for node, _, _, redirects in shell_nodes(root, Context()):
        run = started_command((node.text or b"").decode(errors="surrogatepass"))
        remote = remote_command(run.words) if run else None
        if remote is not None:
            if remote:
                scripts.append(remote)
            if not remote or runs_input_script(remote):
                scripts.extend(match.group(4) for redirect in redirects for match in HEREDOC.finditer(redirect))
    return scripts


_HELM_PART_RE = re.compile(
    r"\b(?P<helm>helm)\s+|(?<=\s)(?P<verb>install|upgrade|rollback)\b|(?P<end>[\n;|&])", _RE_FLAGS
)


def _unparsed_helm_deploys(command: str) -> bool:
    in_helm = False
    next_line = -1
    for part in _HELM_PART_RE.finditer(command):
        if part["helm"]:
            in_helm = True
        elif part["verb"]:
            if in_helm or part.start() == next_line:
                return True
        else:
            next_line = part.end() if in_helm and part["end"] == "\n" else -1
            in_helm = False
    return False


def _helm_deploys(command: str) -> bool:
    from hooks.context.shell_commands import _command, commands

    if "helm" not in command.lower():
        return False
    try:
        texts = [command]
        for text in texts:
            for script in _remote_scripts(text):
                if script not in texts:
                    texts.append(script)
            for tokens in commands(text):
                words, _ = _command([tokens[0].lower(), *tokens[1:]])
                if len(words) > 1 and words[0] == "helm" and words[1].lower() in {"install", "upgrade", "rollback"}:
                    return True
    except ValueError:
        return _unparsed_helm_deploys(command)
    return False


def _whole_command_violation(command: str, stripped: str) -> str | None:
    if _helm_deploys(command):
        return _violation("helm-deploy", "helm install/upgrade/rollback (deploys go through git + ArgoCD)")
    for pattern, rule, description in _WHOLE_CMD_PATTERNS:
        if pattern.search(stripped):
            return _violation(rule, description)
    return None


def check_kubectl_mutation_command(command: str) -> Optional[str]:
    """Return a rejection message if `command` is a forbidden mutation.

    Returns None if the command is allowed.

    Pure function — no side effects, easily testable.

    Whole-command patterns, kubectl cp and scp run on the command with quoted strings and
    heredoc bodies stripped, so text mentions never match. ssh, kubectl exec and docker exec
    run on the original command because they inspect inside the quoted inner command.
    The ssh pattern is anchored at command position so the word ssh inside text never matches.
    """
    if not command:
        return None

    stripped = _strip_quoted_strings(command)
    if reason := _whole_command_violation(command, stripped):
        return reason

    for match in _KUBECTL_EXEC_RE.finditer(command):
        reason = _exec_violation(match.group(1), match.group(2))
        if reason:
            return reason

    for match in _KUBECTL_CP_RE.finditer(stripped):
        if _check_kubectl_cp_into_pod(match.group(1)):
            namespace, pod = _cp_dest_target(match.group(1))
            reason = _violation_or_allow(
                "kubectl-cp-into-pod",
                "kubectl cp <local> <pod>:<path> (copy INTO a pod — push the file via the image build)",
                namespace,
                pod,
            )
            if reason:
                return reason

    for match in _SSH_RE.finditer(command):
        remote = match.group(1)
        for pattern, rule in _SSH_WRITE_PATTERNS:
            if pattern.search(remote):
                return _violation(
                    f"ssh-mutate:{rule}",
                    f"ssh <host> '<command>' with write pattern ({rule})",
                )

    for match in _SCP_RE.finditer(stripped):
        if _check_scp_into_host(match.group(1)):
            return _violation(
                "scp-into-host",
                "scp <local> <host>:<path> (copy INTO host — push via git, not scp)",
            )

    for match in _DOCKER_EXEC_RE.finditer(command):
        body = match.group(1)
        for pattern, rule in _DOCKER_EXEC_MUTATION_PATTERNS:
            if pattern.search(body):
                return _violation(
                    f"docker-exec-mutate:{rule}",
                    f"docker exec with write/install ({rule})",
                )

    return None


def check_kubectl_mutation(payload: dict[str, Any]) -> None:
    """PreToolUse Bash hook entrypoint. Raises BlockAction on violation.

    When bypass mode is active (operator said ``disable controls``), the
    guard steps aside — the operator is explicitly authorizing live
    troubleshooting / experimentation — and logs the pass-through.
    """
    from hooks.hook_manager import BlockAction

    session_id = payload.get("session_id", "")
    if _controls_disabled(session_id):
        from hooks.observability import otel

        otel.emit_event(_OTEL_KUBECTL_MUTATION, {"session.id": session_id, "action": "allow", "bypass": True})
        return

    tool_input = payload.get("tool_input", {}) or {}
    command = tool_input.get("command", "") or ""
    if not isinstance(command, str):
        return
    reason = check_kubectl_mutation_command(command)
    if reason:
        global _last_violation
        _last_violation = reason
        raise BlockAction(reason)
    _log_service_pod_programs(command, session_id, str(payload.get("tool_name", "")))
