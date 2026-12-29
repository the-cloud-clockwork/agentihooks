import hooks.doctrine.search as doctrine_search
from hooks.doctrine.schema import Doctrine, Section


def read() -> bool:
    doctrine = Doctrine(
        sections={
            "ci.3.1": Section("worktree off dev", (), (), {}, id="ci.3.1", title="Create a branch"),
            "ci.3.2": Section("worktree", (), (), {}, id="ci.3.2", title="Cleanup"),
        }
    )
    query, roles, limit = "worktree off dev", ("engineer",), 2
    first = doctrine_search.search(doctrine, query, roles, limit)
    return (
        [key for key, _ in first] == ["ci.3.1", "ci.3.2"]
        and doctrine_search.search(doctrine, "", roles, limit) == []
        and all(doctrine_search.search(doctrine, query, roles, limit) == first for _ in range(3))
    )
