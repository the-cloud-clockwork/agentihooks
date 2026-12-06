def _launch():
    # ruleid: successor-launch-skips-admission
    _write_launcher()


def relaunch():
    # ruleid: successor-launch-skips-admission
    start_seat()
    launch_admission.check()


def _launch():
    _check_successor()
    # ok: successor-launch-skips-admission
    _write_launcher()


def relaunch():
    launch_admission.check()
    # ok: successor-launch-skips-admission
    start_seat()
