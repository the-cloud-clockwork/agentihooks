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


def relaunch() -> None:
    try:
        launch_admission.check()
    except RuntimeError as exc:
        set_pending()
        return str(exc)
    prepare()
    try:
        # ok: successor-launch-skips-admission
        start_seat()
    finally:
        settle()


def relaunch() -> None:
    try:
        launch_admission.check()
    except RuntimeError as exc:
        set_pending()
    # ruleid: successor-launch-skips-admission
    start_seat()


def relaunch() -> None:
    # ruleid: successor-launch-skips-admission
    start_seat()
    try:
        launch_admission.check()
    except RuntimeError as exc:
        return str(exc)
