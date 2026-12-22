import os
import subprocess
from pathlib import Path
from urllib.parse import quote


def current_seat() -> str:
    if not (os.environ.get("AGENTIHOOKS_SWARM") or os.environ.get("AGENTIHOOKS_QUICK_SWARM")):
        return ""
    result = subprocess.run(["agentihooks", "seat", "show"], capture_output=True, text=True, timeout=30, check=True)
    return result.stdout.strip()


def seat_learnings(root: Path, seat: str) -> Path:
    return root / "seat-learnings" / quote(seat or "standalone", safe="") / "learnings.md"


def _append(path: Path, text: str, address: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and address in path.read_text():
        return
    with path.open("a") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())


def record(root: Path, repository: Path, page: dict[str, str]) -> None:
    date, title, address = page["date"], page["title"], page["url"]
    summary = " ".join(("HTML page " + title).replace('"', "'").split()[:20])
    text = f'\n< --- learning [{date.replace("+00:00", "Z")}]: "{summary}" --- >\n\nTitle: {title}\nDate: {date}\nAddress: {address}\nRepository: {page["repository"]}\n\n< --- learning end --- >\n'
    _append(repository / "learnings" / date[:4] / date[5:7] / "learnings.md", text, address)
    _append(seat_learnings(root, page["seat"]), text, address)
    slug = os.environ.get("AGENTIHOOKS_SWARM", "")
    if slug and page["seat"]:
        note = f"HTML page {title}, {date}, {address} because permanent page storage keeps it after this session"
        result = subprocess.run(
            ["agentihooks", "swarm", slug, "learned", note], capture_output=True, text=True, timeout=60
        )
        if result.returncode:
            raise RuntimeError(
                f"Page saved at {address}; its swarm learned note was refused; retry from the permanent catalog"
            )
