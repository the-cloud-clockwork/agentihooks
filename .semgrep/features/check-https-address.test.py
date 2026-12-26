from urllib.request import Request

HOST = "127.0.0.1"

# ruleid: feature-check-https-address
LAB = "http://lab"
# ruleid: feature-check-https-address
READING = {"url": "http://lab:8800", "at": 1}
# ruleid: feature-check-https-address
SINK = "http://probe.invalid"
# ruleid: feature-check-https-address
LOOKALIKE = "http://localhost.example/mcp"
# ruleid: feature-check-https-address
LOOKALIKE_NUMBER = "http://127.0.0.1.example/mcp"
# ruleid: feature-check-https-address
BEHIND_LOGIN = "http://localhost@probe.invalid/"
# ruleid: feature-check-https-address
NUMBERED_SIX = "http://[2001:db8::1]/mcp"
# ruleid: feature-check-https-address
COMMAND = "curl -s http://lab/health"


def asked(port: int) -> Request:
    # ruleid: feature-check-https-address
    return Request(f"http://ledger:{port}/api")


def started(port: int) -> Request:
    # ok: feature-check-https-address
    return Request(f"http://{HOST}:{port}/reload")


# ok: feature-check-https-address
SECURE = "https://lab"
# ok: feature-check-https-address
OWN = "http://localhost:1/mcp"
# ok: feature-check-https-address
LOOPBACK = "http://127.0.0.1:8765/health"
# ok: feature-check-https-address
LOOPBACK_SIX = "http://[::1]:8765/health"
# ok: feature-check-https-address
SCHEME = "http://"
