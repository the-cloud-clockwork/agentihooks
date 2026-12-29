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
