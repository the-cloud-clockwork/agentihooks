# ruleid: feature-master-no-token-route
def _route_kind(self, lane, harness, task, slug, forced=()):
    if forced:
        return "interactive"
    # ruleid: feature-master-no-token-route
    if master_claude_login.enabled(lane, harness) and front_door.holds(slug, task.get("seat", "")):
        # ruleid: feature-master-no-token-route
        return "subscription" if self._master_account_spent() else "interactive"
    return task.get("route_kind") or "subscription"


# ruleid: feature-master-no-token-route
def _route_kind(self, lane, harness, task, forced=()):
    if forced:
        return "interactive"
    return task.get("route_kind") or "subscription"


# ruleid: feature-master-no-token-route
def _route_kind(self, lane, harness, task, forced=()):
    if master_claude_login.enabled(lane, harness):
        # ruleid: feature-master-no-token-route
        return "interactive" if signed_in() else "subscription"
    return task.get("route_kind") or "subscription"


# ok: feature-master-no-token-route
def _route_kind(self, lane, harness, task, forced=()):
    if forced or master_claude_login.enabled(lane, harness or "claude"):
        return "interactive"
    return task.get("route_kind") or "subscription"


# ruleid: feature-master-no-token-route
def _master_account_spent(self):
    return any(row.name != own.name for row in self._quota_eligible("claude", MASTER))


def check(profile, name, args, harness="claude"):
    # ruleid: feature-master-no-token-route
    if harness != "claude" or profile != "master" or re.fullmatch(r"master 1 · \S+", name) is None:
        return args
    return ["--route", "claude-ai", *args]


def check(profile, name, args, harness="claude"):
    # ok: feature-master-no-token-route
    if harness != "claude" or profile != "master" or not name or name.startswith(SLAVES):
        return args
    return ["--route", "claude-ai", *args]


# ruleid: feature-master-no-token-route
TOKEN_FALLBACK = label


def landed(agent):
    # ruleid: feature-master-no-token-route
    return "token fallback" if wanted(agent) else ""


def off_reason(route_kind):
    # ruleid: feature-master-no-token-route
    return "" if route_kind == "interactive" else "fallback auth"


def landed(decided, placement):
    # ruleid: feature-master-no-token-route
    return {"state": "off", "detail": "subscription token fallback"} if placement == "fallback" else decided


def landed(agent):
    # ok: feature-master-no-token-route
    return CLAUDE_AI_LOGIN if agent.route_kind in LOGIN_ROUTES else ""
