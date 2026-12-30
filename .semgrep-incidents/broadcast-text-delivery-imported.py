import importlib
from importlib.util import find_spec

# ruleid: broadcast-text-delivery-imported
import hooks.context.broadcast_text

# ruleid: broadcast-text-delivery-imported
import hooks.context.broadcast_text as delivery

# ruleid: broadcast-text-delivery-imported
from hooks.context.broadcast_text import check_and_inject_broadcasts

# ruleid: broadcast-text-delivery-imported
from hooks.context.broadcast_text import pretool_blocks as blocks

# ruleid: broadcast-text-delivery-imported
from hooks.context import broadcast_text

# ruleid: broadcast-text-delivery-imported
from hooks.context import broadcast, broadcast_text

# ruleid: broadcast-text-delivery-imported
HAS_TEXT = find_spec("hooks.context.broadcast_text") is not None

# ruleid: broadcast-text-delivery-imported
module = importlib.import_module("hooks.context.broadcast_text")

# ok: broadcast-text-delivery-imported
from hooks.context import broadcast

# ok: broadcast-text-delivery-imported
from hooks.context.broadcast import get_active_sessions

# ok: broadcast-text-delivery-imported
from scripts.inbox import channel_send

# ok: broadcast-text-delivery-imported
FOUND = find_spec("hooks.context.broadcast") is not None
