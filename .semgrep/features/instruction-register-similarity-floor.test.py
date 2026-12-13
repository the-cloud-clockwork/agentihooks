from typing import Any

from scripts.instruction_register.engine import Register
from scripts.instruction_register.model import Floors

EMBEDDER: Any = None
RERANKER: Any = None
JUDGE: Any = None
STORE: Any = None
SOURCE: Any = None
FLOORS = Floors()

# ruleid: feature-instruction-register-similarity-floor
bare = Register(EMBEDDER, RERANKER, JUDGE, STORE, SOURCE)

# ruleid: feature-instruction-register-similarity-floor
limited = Register(EMBEDDER, RERANKER, JUDGE, STORE, SOURCE, candidate_limit=10)

# ok: feature-instruction-register-similarity-floor
configured = Register(EMBEDDER, RERANKER, JUDGE, STORE, SOURCE, floors=FLOORS)

# ok: feature-instruction-register-similarity-floor
both = Register(EMBEDDER, RERANKER, JUDGE, STORE, SOURCE, candidate_limit=10, floors=FLOORS)
