from scripts.feature_checks import stand_in_path


def own_path() -> bool:
    from scripts import serena_router_daemon

    with stand_in_path.session("dead", "uvx") as (dead, tools):
        text = serena_router_daemon.render_unit("/installed/bin/python")
    line = next(line for line in text.splitlines() if line.startswith('Environment="PATH='))
    return str(tools) in line and str(dead) not in line and "/mnt/data/bin" not in line
