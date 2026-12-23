import argparse
import json
import subprocess
from pathlib import Path

from scripts.lifecycle import html_pages, html_service


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve or find retained HTML pages at one fixed local address")
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--repository", type=Path)
    parser.add_argument("--seat", default="")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--save-only", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--port", type=int, default=html_pages.PORT, choices=(html_pages.PORT,))
    args = parser.parse_args(argv)
    if args.stop:
        subprocess.run(["systemctl", "--user", "stop", html_service.UNIT], check=True)
        print(json.dumps({"stopped": True, "files_kept": True}))
        return 0
    entries = (
        html_pages.import_pages(args.directory, args.repository or Path.cwd())
        if args.directory
        else html_pages.list_pages(args.repository, args.seat)
    )
    if args.list or args.save_only:
        print(json.dumps(entries, ensure_ascii=False))
        return 0
    html_service.ensure_running()
    print(
        json.dumps(
            {"url": html_pages.ADDRESS, "pages": entries, "scope": "opens only on this machine"}, ensure_ascii=False
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
