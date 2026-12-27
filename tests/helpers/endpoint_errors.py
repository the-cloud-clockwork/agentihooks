"""The urllib error a plain HTTP port raises when asked to speak TLS."""

import ssl
import urllib.error

PLAIN_PORT = "WRONG_VERSION_NUMBER"


def plain_port() -> urllib.error.URLError:
    refused = ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1010)")
    refused.reason = PLAIN_PORT
    return urllib.error.URLError(refused)
