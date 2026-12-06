def main() -> None:
    # ruleid: successor-launch-skips-admission
    _write_launcher()


def relaunch() -> None:
    # ruleid: successor-launch-skips-admission
    start_seat()
    launch_admission.check()


def main() -> None:
    _check_successor()
    # ok: successor-launch-skips-admission
    _write_launcher()


def relaunch() -> None:
    launch_admission.check()
    # ok: successor-launch-skips-admission
    start_seat()
