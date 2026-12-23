import argparse
import html
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from scripts.lifecycle import html_pages


def index() -> bytes:
    rows = "".join(
        f'<tr><td>{html.escape(page["repository"])}</td><td><a href="{html.escape(page["url"], quote=True)}">{html.escape(page["title"])}</a></td><td>{html.escape(page["date"])}</td><td>{html.escape(page["seat"])}</td></tr>'
        for page in html_pages.list_pages()
    )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Saved HTML pages</title><style>body{font:16px system-ui;background:#010104;color:#eee;margin:2rem}a{color:#8ab4ff}table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:.8rem;border-bottom:1px solid #333}main{overflow-x:auto}h1{font-size:1.6rem}</style>"
        "<body><h1>Saved HTML pages</h1><p>Permanent pages grouped by repository. Addresses open on this machine.</p><main><table><thead><tr><th>Repository</th><th>Page</th><th>Created</th><th>Seat</th></tr></thead><tbody>"
        + rows
        + "</tbody></table></main></body></html>"
    ).encode()


def content(request: str) -> tuple[bytes, str] | None:
    path = unquote(urlsplit(request).path)
    if path in {"/", "/index.html"}:
        return index(), "text/html; charset=utf-8"
    if path == "/health":
        return b"agentihooks-html-pages", "text/plain"
    relative = Path(path.lstrip("/"))
    if not relative.parts or relative.parts[0] != "pages" or any(part.startswith(".") for part in relative.parts):
        return None
    directory = (html_pages.root() / "pages").resolve()
    file = (html_pages.root() / relative).resolve()
    if not file.is_relative_to(directory) or not file.is_file() or file.suffix.lower() not in html_pages.EXTENSIONS:
        return None
    return file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        found = content(self.path)
        if found is None:
            self.send_error(404)
            return
        payload, kind = found
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return


def make_server(port: int = html_pages.PORT) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve permanent HTML pages on this machine")
    parser.add_argument("--port", type=int, default=html_pages.PORT, choices=(html_pages.PORT,))
    args = parser.parse_args(argv)
    with make_server(args.port) as server:
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
