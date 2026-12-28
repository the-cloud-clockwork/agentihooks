from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.client.transports import StreamableHttpTransport


async def decline(message: str, response_type: object, params: object, context: object) -> ElicitResult:
    return ElicitResult(action="decline")


def connect(url: str, caller: str) -> Client:
    if not caller or caller.startswith("${"):
        raise ValueError("A concrete caller identity is required")
    transport = StreamableHttpTransport(url, headers={"x-runbook-caller": caller})
    return Client(transport, mode="legacy", elicitation_handler=decline, timeout=30, init_timeout=10)
