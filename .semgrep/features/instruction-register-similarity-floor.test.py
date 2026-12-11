from typing import Any

from scripts.instruction_register.engine import Register

EMBEDDER: Any = None
RERANKER: Any = None
JUDGE: Any = None
STORE: Any = None
SOURCE: Any = None
FLOOR = 0.7

# ruleid: feature-instruction-register-similarity-floor
bare = Register(EMBEDDER, RERANKER, JUDGE, STORE, SOURCE)

# ruleid: feature-instruction-register-similarity-floor
relevance_only = Register(EMBEDDER, RERANKER, JUDGE, STORE, SOURCE, relevance_floor=0.5)

# ok: feature-instruction-register-similarity-floor
configured = Register(EMBEDDER, RERANKER, JUDGE, STORE, SOURCE, similarity_floor=FLOOR)

# ok: feature-instruction-register-similarity-floor
both = Register(EMBEDDER, RERANKER, JUDGE, STORE, SOURCE, relevance_floor=0.5, similarity_floor=FLOOR)
