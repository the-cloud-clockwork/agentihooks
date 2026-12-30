import sys
import time
from pathlib import Path

from scripts.stream_keeper.files import keep

if __name__ == "__main__":
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    if sys.argv[1] == "bare":
        # ruleid: copy-before-a-start-never-stops-the-server
        print(keep(Path(sys.argv[2]), Path(sys.argv[3]), [], stamp))
    elif sys.argv[1] == "other error":
        try:
            # ruleid: copy-before-a-start-never-stops-the-server
            print(keep(Path(sys.argv[2]), Path(sys.argv[3]), [], stamp))
        except ValueError as error:
            print(f"no copy: {error!r}")
    elif sys.argv[1] == "only the drive":
        try:
            # ruleid: copy-before-a-start-never-stops-the-server
            print(keep(Path(sys.argv[2]), Path(sys.argv[3]), [], stamp))
        except OSError as error:
            print(f"no copy: {error!r}")
    else:
        try:
            # ok: copy-before-a-start-never-stops-the-server
            print(keep(Path(sys.argv[2]), Path(sys.argv[3]), [], stamp))
        except Exception as error:
            print(f"no copy: {error!r}")
