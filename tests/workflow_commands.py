"""Keep test node ids from harming the job log they are printed in: `gh run view` drops the rest of a log at a line
over 64 KiB. scripts.ci_test_ids holds the ids the runner would act on."""

LONGEST_VALUE = 16_384


def short_id(value: object, name: str) -> str | None:
    """The test id of a parametrized value too long for one line of the job log; None leaves pytest its own."""
    if isinstance(value, str | bytes) and len(ascii(value)) > LONGEST_VALUE:
        return f"{name}-of-{len(value)}"
    return None
