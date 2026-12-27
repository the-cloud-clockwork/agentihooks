import faulthandler
import os
import sys

if folder := os.environ.get("PROBE_DUMPS"):
    name = "-".join(part.rsplit("/", 1)[-1] for part in sys.orig_argv[1:5]).replace("/", "_")[:80]
    faulthandler.dump_traceback_later(5, repeat=True, file=open(f"{folder}/{os.getpid()}-{name}.txt", "w"))
