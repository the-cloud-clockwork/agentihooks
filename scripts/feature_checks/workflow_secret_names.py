"""Live check that the installed secret guard passes a workflow line that only names a secret and refuses every line that
holds a value beside it."""

NAME = "PROBE_APP_PRI" + "VATE_KEY"
REFERENCE = f"${{{{ secrets.{NAME} }}}}"
DECLARED = f"secrets:\n  {NAME}:\n    required: true\n"
VALUE = "probe0value0probe"
NAMED = (DECLARED, f"{NAME}: {REFERENCE}\n")
HELD = (
    f"{DECLARED}  {NAME}: {VALUE}\n",
    f"{DECLARED}    default: {VALUE}\n",
    f"{NAME}: {REFERENCE}\n{NAME}: {VALUE}\n",
    f"{NAME}: {REFERENCE}{VALUE}\n",
    f"{NAME}: ${{{{ secrets.{NAME} || '{VALUE}' }}}}\n",
)


def told_apart() -> bool:
    """Whether both named forms pass and each form that holds a value is refused."""
    from hooks.secrets import scan

    passed = not any(scan(text, mode="standard") for text in NAMED)
    return passed and all(scan(text, mode="standard") == ["generic_secret"] for text in HELD)
