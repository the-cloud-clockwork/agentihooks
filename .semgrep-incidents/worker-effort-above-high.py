# ruleid: worker-effort-above-high
DEFAULT = ("medium", "xhigh")
# ruleid: worker-effort-above-high
DEFAULT = ("medium", "max")
# ok: worker-effort-above-high
DEFAULT = ("medium", "high")
# ruleid: worker-effort-above-high
OTHER_MASTER = "xhigh"
# ok: worker-effort-above-high
OTHER_MASTER = "high"
# ruleid: worker-effort-above-high
SONNET_EFFORT = "xhigh"
# ok: worker-effort-above-high
SONNET_EFFORT = "high"
# ruleid: worker-effort-above-high
STEPS = ((SONNET, SONNET_EFFORT), ("", "medium"), ("", "high"), ("", "xhigh"))
# ok: worker-effort-above-high
STEPS = ((SONNET, SONNET_EFFORT), ("", "medium"), ("", "high"))


class Crew:
    # ruleid: worker-effort-above-high
    scouts: Stage = Stage(5, "opus", "max")
    # ruleid: worker-effort-above-high
    fixers: Stage = Stage(5, "opus", "xhigh")
    # ok: worker-effort-above-high
    critics: Stage = Stage(3, "fable", "high")
