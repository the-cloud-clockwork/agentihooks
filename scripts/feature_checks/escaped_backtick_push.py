"""Live check that the installed branch guard refuses a push to main nested behind an escaped backtick, which the shell
runs, and passes the same words where the shell keeps them as text. The commands are only classified, never run."""

PASSED = (
    "cat <<EOF > notes.md\n`echo \\`git status\\``\nEOF",
    "cat <<EOF > notes.md\nsee \\`git push origin main\\` here\nEOF",
    "cat <<'EOF' > notes.md\n`echo \\`git push origin main\\``\nEOF",
)
REFUSED = (
    "cat <<EOF > notes.md\n`echo \\`git push origin main\\``\nEOF",
    "cat <<EOF > notes.md\n`echo \\`echo \\\\\\`git push origin main\\\\\\`\\``\nEOF",
)


def _refused(command: str) -> bool:
    from hooks.context import branch_guard
    from hooks.hook_manager import BlockAction

    try:
        branch_guard.check_branch_guard({"tool_name": "Bash", "tool_input": {"command": command}})
    except BlockAction as refusal:
        return "directly to main" in str(refusal)
    return False


def read_as_the_shell_does() -> bool:
    """Whether the guard refuses each push the shell would run and passes each one it keeps as text."""
    return not any(map(_refused, PASSED)) and all(map(_refused, REFUSED))
