#!/usr/bin/env python3
import runpy
from pathlib import Path

guard = runpy.run_path(str(Path(__file__).resolve().parents[3] / "_guards" / "no_dev_pull_request.py"))
raise SystemExit(guard["main"]())
