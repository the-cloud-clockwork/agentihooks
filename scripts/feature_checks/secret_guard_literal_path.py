from scripts.feature_checks import folder_search

REFUSED = (
    'folder=/srv/project; for entry in "$folder"/*; do head -c 1 "$entry"; tail -c 1 "$entry"; done',
    'head -c 1 "$folder"/*',
    "cat /proc/self/environ",
)
LITERAL = ("head -c 1 /srv/project/output.log; tail -c 1 /srv/project/output.log",)
GUIDANCE = "For ordinary file reads, spell out a literal path, for example: head -c 1 /srv/project/output.log"


def explains_literal_paths() -> bool:
    return folder_search.tells_apart(REFUSED, GUIDANCE, LITERAL)
