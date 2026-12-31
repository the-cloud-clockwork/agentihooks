def holds() -> bool:
    from scripts.swarm_ledger import storage

    return storage.prompt_reads_shared()
