def _unchosen(lane):
    # ruleid: feature-seat-class-table
    return "claude" if lane == MASTER else ""


def _login_harness(lane, task):
    # ruleid: feature-seat-class-table
    return "claude" if lane == MASTER and master_claude_login.logins() else ""


def _titled(slug, lane, seat):
    # ruleid: feature-seat-class-table
    return ["--title", masters.title(slug, seat)] if lane in MASTER_LANES else []


def decision(lane, harness, route_kind, slug, login, seat):
    # ruleid: feature-seat-class-table
    if lane != MASTER or harness != "claude":
        return {}
    return {"state": "on", "detail": masters.title(slug, seat)}


def check(profile, name, args, harness="claude"):
    # ruleid: feature-seat-class-table
    if harness != "claude" or profile != "master" or not name:
        return args
    return ["--route", "claude-ai", *args]


# ok: feature-seat-class-table
def _unchosen(login):
    return "claude" if seat_classes.slotted(login) else ""


def _login_harness(lane, task, login=""):
    # ok: feature-seat-class-table
    if lane == SLAVE:
        return task["harness"]
    # ok: feature-seat-class-table
    return "claude" if seat_classes.slotted(login) and master_claude_login.logins() else ""


def decision(lane, harness, route_kind, slug, login, seat, seated=None):
    # ok: feature-seat-class-table
    if seated.remote != seat_classes.ON or harness != "claude":
        return {}
    return {"state": "on", "detail": seated.title}


def _lane_default(lane, agent, chosen, config=None):
    # ok: feature-seat-class-table
    if lane == MASTER:
        return model_pick.master(config, agent)
    return default_models.model(config, agent)


def sessions(agents):
    # ruleid: feature-seat-class-table
    return [agent for agent in agents if agent.lane in (MASTER, SLAVE) and agent.harness == "claude"]


def _agents(agents):
    # ruleid: feature-seat-class-table
    return [agent for agent in agents if agent.lane not in ("master", "slave")]


def refused_login(store, slug, agent):
    # ruleid: feature-seat-class-table
    return read(store, slug, agent) if agent.lane in (MASTER_LANE, SLAVE) else None


def a_new_place(lane, hives):
    # ruleid: feature-seat-class-table
    return hives if lane == placement.MASTER else []


def seats(self, lane, rows):
    # ruleid: feature-seat-class-table
    if lane == MASTER and self.harness == "claude":
        return []
    # ok: feature-seat-class-table
    return rows if lane == MASTER else reserved_accounts(rows)


def spawn(lane, route_kind, seated):
    # ruleid: feature-seat-class-table
    if route_kind == "interactive" and (lane in MASTER_LANES or seat_classes.slotted(seated.login)):
        return "claude"
    # ok: feature-seat-class-table
    if route_kind == "interactive" and seated.login != seat_classes.POOL:
        return "claude"
    # ok: feature-seat-class-table
    return "master affinity" if lane == MASTER else "lane harness"


# ok: feature-seat-class-table
def sessions(store, slug, agents):
    return [agent for agent in agents if seat_classes.on_login(agent, partial(store.config, slug))]


def uncapped(machine, lane):
    # ok: feature-seat-class-table
    return machine == ROOT and lane in (MASTER, SLAVE)
