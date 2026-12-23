#!/usr/bin/env python3
import runpy
from pathlib import Path

guard = runpy.run_path(str(Path(__file__).resolve().parents[1] / "roles" / "_guards" / "order_limit.py"))
raise SystemExit(guard["main"]())
