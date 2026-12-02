def repository_name(value: str) -> str:
    return value.rstrip("/").removesuffix(".git").rpartition("/")[2].lower()


def set_branch(branches: dict[str, str], repository: str, branch: str) -> dict[str, str]:
    name = repository_name(repository)
    return {
        alias: branch if repository_name(alias) == name else current
        for alias, current in branches.items()
        if branch or repository_name(alias) != name
    }
