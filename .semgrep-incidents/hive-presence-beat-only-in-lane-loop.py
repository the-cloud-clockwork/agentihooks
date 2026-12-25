import threading


def serve(environ: dict) -> object:
    # ruleid: hive-presence-beat-only-in-lane-loop
    thread = threading.Thread(target=_serve, args=(environ,), name="lane-spokes", daemon=True)
    thread.start()
    return thread


def serve(environ: dict) -> object:
    # ruleid: hive-presence-beat-only-in-lane-loop
    thread = threading.Thread(target=_serve, args=(environ,), name="lane-spokes", daemon=True)
    thread.start()
    beats = threading.Thread(target=_present, args=(environ, thread.is_alive), daemon=True)
    return thread


def serve(environ: dict) -> object:
    # ok: hive-presence-beat-only-in-lane-loop
    thread = threading.Thread(target=_serve, args=(environ,), name="lane-spokes", daemon=True)
    thread.start()
    beats = threading.Thread(target=_present, args=(environ, thread.is_alive), daemon=True)
    beats.start()
    return thread
