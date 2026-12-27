"""`python -m scripts.stream_keeper SETTINGS.json` runs the keeper until it is ended."""

import asyncio
import json
import sys
from pathlib import Path

from scripts.stream_keeper.service import Settings, run

if __name__ == "__main__":
    asyncio.run(run(Settings.load(Path(sys.argv[1])), lambda line: print(json.dumps(line), flush=True)))
