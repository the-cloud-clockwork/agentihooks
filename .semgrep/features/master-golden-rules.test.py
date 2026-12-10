import hashlib
import os
from pathlib import Path

# ok: feature-master-golden-rules
GOLDEN_SHA256 = "81ff2a3df4edbbed2899cfffb6d15d3697f520be1601f8268d80924da3b376b7"

# ruleid: feature-master-golden-rules
GOLDEN_SHA256 = hashlib.sha256(Path("golden-rules.md").read_bytes()).hexdigest()

# ruleid: feature-master-golden-rules
GOLDEN_SHA256 = os.environ["GOLDEN_SHA256"]

# ruleid: feature-master-golden-rules
GOLDEN_SHA256 = Path("golden-rules.sha256").read_text().strip()
