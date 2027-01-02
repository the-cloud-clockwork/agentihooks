import argparse
import base64
import hashlib
import http.client
import json
import mimetypes
import os
import re
import secrets
import socket
import ssl
import stat
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit

from scripts.lifecycle import html_pages

INTERNAL = "https://artifacts.internal.homeofanton.com"
NAMESPACE = "anton-artifacts-v1"
ASSETS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".css",
    ".js",
    ".woff",
    ".woff2",
    ".mp4",
    ".ico",
    ".pdf",
    ".avif",
}


def key_path() -> Path:
    return Path(os.environ["ANTON_ARTIFACTS_SSH_KEY"]).expanduser()


def configured() -> bool:
    if not os.getenv("ANTON_ARTIFACTS_INTERNAL_URL") or not os.getenv("ANTON_ARTIFACTS_SSH_KEY"):
        return False
    if os.getenv("ANTON_ARTIFACTS_SIGNER") != "workbench":
        return True
    key = key_path()
    try:
        info = key.stat(follow_symlinks=False)
        return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0
    except OSError:
        return False


def private_address() -> str:
    address = os.getenv("AGENTIHOOKS_ARTIFACTS_ADDRESS")
    if not address:
        raise ValueError("Set AGENTIHOOKS_ARTIFACTS_ADDRESS to the network address of the artifact library.")
    return address


class PrivateConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        raw = socket.create_connection((private_address(), 443), timeout=60)
        try:
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def connection() -> http.client.HTTPConnection:
    origin = os.environ["ANTON_ARTIFACTS_INTERNAL_URL"].rstrip("/")
    if origin == INTERNAL:
        return PrivateConnection("artifacts.internal.homeofanton.com", timeout=60)
    parts = urlsplit(origin)
    loopback = parts.scheme == "http" and re.fullmatch(r"127\.0\.0\.1:[0-9]{2,5}", parts.netloc)
    if loopback and origin == f"{parts.scheme}://{parts.netloc}":
        return http.client.HTTPConnection("127.0.0.1", parts.port, timeout=60)
    raise ValueError("An internal Artifact service or loopback tunnel is required")


def request(method: str, target: str, data: bytes = b"") -> bytes:
    if not configured():
        raise ValueError("The internal artifact connection is not configured")
    client = connection()
    signer = os.getenv("ANTON_ARTIFACTS_SIGNER", "agent")
    if not re.fullmatch(r"[a-z0-9_-]{1,48}", signer):
        raise ValueError("Invalid signer")
    stamp, nonce = str(int(time.time())), secrets.token_hex(16)
    message = "\n".join((NAMESPACE, signer, stamp, nonce, method, target, hashlib.sha256(data).hexdigest())).encode()
    key = str(key_path())
    subprocess.run(
        ["ssh-keygen", "-y", "-P", "", "-f", key],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=5,
    )
    signature = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-q", "-n", NAMESPACE, "-f", key],
        input=message,
        capture_output=True,
        check=True,
        timeout=8,
        env={**os.environ, "SSH_ASKPASS_REQUIRE": "never"},
    ).stdout
    proof = ".".join((signer, stamp, nonce, base64.b64encode(signature).decode()))
    kind = (
        "application/json"
        if method == "PATCH" or target in {"/containers", "/search", "/move"}
        else "application/octet-stream"
    )
    try:
        client.request(method, target, data, {"X-Library-Auth": proof, "Content-Type": kind})
        response = client.getresponse()
        if response.status // 100 != 2:
            raise RuntimeError(f"Artifact service returned HTTP {response.status}")
        return response.read()
    finally:
        client.close()


IMAGE_MAP = """(()=>{
 const images=__ASSETS__;
 const replace=img=>{const key=img.getAttribute("src");if(Object.hasOwn(images,key))img.src=images[key]};
 new MutationObserver(changes=>{for(const entry of changes){
   if(entry.type==="attributes")replace(entry.target);
   for(const node of entry.addedNodes)if(node.nodeType===1){
     if(node.tagName==="IMG")replace(node);
     node.querySelectorAll("img").forEach(replace);
   }
 }}).observe(document,{subtree:true,childList:true,attributes:true,attributeFilter:["src"]});
})();"""


def dynamic_images(root: Path, text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for folder in ("images", "assets"):
        if not re.search(rf"""["']{folder}/["']\s*\+""", text):
            continue
        for path in sorted((root / folder).glob("*")):
            if path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg"}:
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
                continue
            if not re.search(rf"""["']{re.escape(path.stem)}["']""", text):
                continue
            mime = mimetypes.guess_type(path.name)[0]
            result[path.relative_to(root).as_posix()] = (
                f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()
            )
    return result


def inline_assets(page: Path) -> bytes:
    root = page.parent.resolve()

    def embed(text: str, folder: Path, depth: int) -> str:
        def replace(match: re.Match[str]) -> str:
            source = urlsplit(match[2])
            if source.scheme or source.netloc or not source.path or depth > 6:
                return match[0]
            path = (folder / unquote(source.path)).resolve()
            if not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() not in ASSETS:
                return match[0]
            if any(part.startswith(".") for part in path.relative_to(root).parts):
                return match[0]
            data = path.read_bytes()
            if path.suffix.lower() == ".css":
                data = embed(data.decode(), path.parent, depth + 1).encode()
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            return match[1] + f"data:{mime};base64," + base64.b64encode(data).decode()

        return re.sub(
            r"""((?:\b(?:src|href|poster)\s*=\s*["']|url\(\s*["']?))([^"'<>\s)]+)""", replace, text, flags=re.I
        )

    original = page.read_text(encoding="utf-8")
    rendered = embed(original, root, 0)
    resources = dynamic_images(root, original)
    if resources:
        marker = (
            "<script>" + IMAGE_MAP.replace("__ASSETS__", json.dumps(resources).replace("<", "\\u003c")) + "</script>"
        )
        rendered = re.sub(r"<head\b[^>]*>", lambda match: match[0] + marker, rendered, count=1, flags=re.I)
    return rendered.encode()


def publish(page: html_pages.Page) -> dict[str, Any]:
    path = Path(page["file"])
    repo = Path(page["repository"]).name
    source = page["source"]
    title = page["title"][:256]
    temporary = "/.render-" in source
    logical_name = " ".join(unicodedata.normalize("NFKC", title).casefold().split())
    origin = "render:" + logical_name if temporary else source
    identity = hashlib.sha256((repo + "\n" + origin).encode()).hexdigest()
    params = {"name": title, "filename": path.name, "source": "page-" + identity}
    if temporary:
        params["legacy_source"] = "page-" + page["id"]
    if page.get("update_slug"):
        params["slug"] = page["update_slug"]
    params.update(repository=repo, seat=page["seat"], generated=page["date"], producer="create-html-artifact")
    return json.loads(request("POST", "/files?" + urlencode(params), inline_assets(path)))


def save_remote(page: html_pages.Page) -> html_pages.Page:
    if not configured():
        return page
    try:
        entry = publish(page)
        return {**page, "artifact_url": entry["version_url"], "bookmark": entry["url"]}
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError, http.client.HTTPException) as exc:
        print(
            f"Artifact sync deferred ({type(exc).__name__}). Local copy retained. Retry with --sync.", file=sys.stderr
        )
        return page


def search(query: str, filters: dict[str, Any]) -> bytes:
    payload = json.dumps({"query": query, "filters": filters}).encode()
    ranked = json.loads(request("POST", "/search", payload))
    if ranked["mode"] == "literal":
        print("Semantic search unavailable. Showing title matches only.", file=sys.stderr)
    if ranked["truncated"]:
        print("Showing the first five results. Refine the filters for further matches.", file=sys.stderr)
    if not ranked["items"]:
        return b"[]"
    catalog = {row["slug"]: row for row in json.loads(request("GET", "/items")) if row["kind"] == "file"}
    return json.dumps([catalog[hit["slug"]] for hit in ranked["items"] if hit["slug"] in catalog]).encode()


def main() -> int:
    parser = argparse.ArgumentParser(description="Publish, find and organize private Anton artifacts")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--sync", action="store_true")
    modes.add_argument("--search")
    modes.add_argument("--upload", type=Path)
    modes.add_argument("--get", metavar="SLUG")
    modes.add_argument("--container", metavar="NAME")
    modes.add_argument("--edit", metavar="SLUG")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--parent")
    parser.add_argument("--name")
    parser.add_argument("--version", type=int)
    parser.add_argument("--start", metavar="YYYY-MM-DD")
    parser.add_argument("--end", metavar="YYYY-MM-DD")
    parser.add_argument("--update", metavar="SLUG", help="Append a version to an existing artifact")
    parser.add_argument("--metadata", type=json.loads)
    parser.add_argument("--repository", type=Path)
    args = parser.parse_args()
    if not configured():
        parser.error("Configure both the internal address and SSH key first")
    if os.environ["ANTON_ARTIFACTS_INTERNAL_URL"].rstrip("/") == INTERNAL:
        try:
            private_address()
        except ValueError as missing:
            parser.exit(2, f"{missing}\n")
    if args.update and not args.upload:
        parser.error("--update requires --upload FILE")
    if args.sync:
        pages = html_pages.list_pages(args.repository)
        results = [save_remote(p) for p in reversed(pages)]
        print(json.dumps([p.get("artifact_url") for p in results]))
        return int(any("artifact_url" not in p for p in results))
    if args.search is not None:
        filters: dict[str, Any] = {
            "start": args.start,
            "end": args.end,
            "name": args.name,
            "container": args.parent,
            "metadata": args.metadata or {},
        }
        result = search(args.search, {key: value for key, value in filters.items() if value is not None})
    elif args.upload:
        params = {
            "filename": args.upload.name,
            "name": args.name or args.upload.name,
            "parent": args.parent or "inputs",
        }
        if args.update:
            params["slug"] = args.update
        result = request("POST", "/files?" + urlencode(params), args.upload.read_bytes())
    elif args.get:
        if not args.output:
            parser.error("--get requires --output")
        suffix = f"?v={args.version}" if args.version else ""
        content = request("GET", f"/items/{args.get}/file{suffix}")
        with args.output.open("xb") as dest:
            dest.write(content)
        return 0
    else:
        changes = {"name": args.container or args.name, "parent": args.parent, "metadata": args.metadata}
        payload = json.dumps({k: v for k, v in changes.items() if v is not None}).encode()
        result = (
            request("POST", "/containers", payload)
            if args.container
            else request("PATCH", f"/items/{args.edit}", payload)
        )
    print(result.decode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
