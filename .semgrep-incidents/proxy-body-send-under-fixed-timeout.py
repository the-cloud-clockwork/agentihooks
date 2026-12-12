from http.client import HTTPConnection

UPSTREAM_TIMEOUT = 30
UPLOAD_FLOOR = 128 * 1024


def send_timeout(body: bytes | None) -> float:
    return max(UPSTREAM_TIMEOUT, len(body or b"") / UPLOAD_FLOOR)


def fixed(connection: HTTPConnection, method: str, target: str, body: bytes | None, headers: dict[str, str]) -> None:
    # ruleid: proxy-body-send-under-fixed-timeout
    connection.request(method, target, body=body, headers=headers)


def fixed_short(connection: HTTPConnection, method: str, target: str, body: bytes | None) -> None:
    if body is not None:
        connection.connect()
        connection.sock.settimeout(UPSTREAM_TIMEOUT)
    # ruleid: proxy-body-send-under-fixed-timeout
    connection.request(method, target, body=body, headers={})


def positional(connection: HTTPConnection, method: str, target: str, body: bytes | None) -> None:
    # ruleid: proxy-body-send-under-fixed-timeout
    connection.request(method, target, body)


def scaled(connection: HTTPConnection, method: str, target: str, body: bytes | None, headers: dict[str, str]) -> None:
    if body is not None:
        connection.connect()
        connection.sock.settimeout(send_timeout(body))
    # ok: proxy-body-send-under-fixed-timeout
    connection.request(method, target, body=body, headers=headers)
