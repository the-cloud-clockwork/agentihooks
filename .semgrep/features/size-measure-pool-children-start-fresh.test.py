def spawned(needed, sources):
    # ok: feature-size-measure-pool-children-start-fresh
    with ProcessPoolExecutor(mp_context=multiprocessing.get_context("spawn")) as pool:
        return list(pool.map(functions, needed))


def defaulted(needed):
    # ruleid: feature-size-measure-pool-children-start-fresh
    with ProcessPoolExecutor() as pool:
        return list(pool.map(functions, needed))


def forked(needed):
    # ruleid: feature-size-measure-pool-children-start-fresh
    with ProcessPoolExecutor(mp_context=multiprocessing.get_context("fork")) as pool:
        return list(pool.map(functions, needed))


def sized(needed):
    # ruleid: feature-size-measure-pool-children-start-fresh
    with ProcessPoolExecutor(4) as pool:
        return list(pool.map(functions, needed))
