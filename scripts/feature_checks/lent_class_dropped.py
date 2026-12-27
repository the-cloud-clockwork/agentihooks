"""Live check that the installed cleanup of lent modules leaves no class of a dropped module on its package."""

from types import ModuleType

from scripts.feature_checks import loaded_modules

PACKAGE, PART = "lent_class_probe", "lent_class_probe.part"


def dropped() -> bool:
    """Whether the package keeps its own class and loses the part and the class it took from there."""
    package, part = ModuleType(PACKAGE), ModuleType(PART)
    own, made = type("Own", (), {"__module__": PACKAGE}), type("Made", (), {"__module__": PART})
    vars(package)["Own"] = own
    vars(part)["Made"] = made
    with loaded_modules.lent({PACKAGE: package}):
        with loaded_modules.lent({PART: part}):
            vars(package).update(part=part, Made=made)
        return vars(package).keys() & {"Own", "Made", "part"} == {"Own"}
