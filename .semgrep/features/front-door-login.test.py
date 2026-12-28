# ruleid: feature-front-door-route-check
def _agent_command(spec, report, name, agent_args, environ, directory):
    command = ["agentihooks", "claude", *agent_args]
    before = ""
    return _profile_command(command, spec), before


# ok: feature-front-door-route-check
def _agent_command(spec, report, name, agent_args, environ, directory):
    command = ["agentihooks", "claude", *agent_args]
    command = [*command[:2], *front_door_route.check(spec.profile, spec.title or name, command[2:])]
    before = ""
    return _profile_command(command, spec), before


def launch_claude(binary, args, environ, report):
    # ruleid: feature-front-door-no-token
    environ["AH_CC_TOKEN_worker"] = credential
    # ruleid: feature-front-door-no-token
    return login.launch_token(binary, args, environ, report)


def check(profile, name, args):
    # ruleid: feature-front-door-no-token
    return ["--env", "CLAUDE_CODE_OAUTH_TOKEN", credential]

def _front(environ, cwd):
    # ruleid: feature-front-door-no-token
    return login.launch_token(binary, args, environ, report)


def _front(environ, cwd):
    target, found = login.prepare(environ, cwd)
    try:
        native_login.check(child, found)
    except native_login.LoginError as exc:
        login.release(target, environ)
        # ruleid: feature-front-door-slot-move
        raise login.LoginRefused(str(exc)) from exc
    return child, found, number


def _front(environ, cwd):
    target, found = login.prepare(environ, cwd)
    try:
        native_login.check(child, found)
    except native_login.LoginError as exc:
        moved = login.move(environ, cwd, target)
        if moved is None:
            login.release(target, environ)
            # ok: feature-front-door-slot-move
            raise login.LoginRefused(str(exc)) from exc
        target, found = moved
    return child, found, number


def _front(environ, cwd):
    target, found = login.prepare(environ, cwd)
    try:
        native_login.check(child, found)
    except native_login.LoginError as exc:
        moved = login.move(environ, cwd, target)
        login.release(target, environ)
        # ruleid: feature-front-door-slot-move
        raise login.LoginRefused(str(exc)) from exc
    return child, found, number


def launch_claude(binary, args, environ, report):
    # ok: feature-front-door-no-token
    return execute("claude", found, child, invoke)


def launch_claude(binary, args, environ, report):
    try:
        child, found, number = _front(environ, cwd)
    except login.LoginRefused as exc:
        if front and str(exc) == native_login.EXPIRED:
            # ruleid: feature-front-door-no-token
            return login.launch_token(binary, args, environ, report)
        if front:
            # ruleid: feature-front-door-no-token
            return login.launch_token(binary, args, environ, report)
        raise


def launch_claude(binary, args, environ, report):
    try:
        child, found, number = _front(environ, cwd)
    except login.LoginRefused as exc:
        if forced or (front and (str(exc) == native_login.EXPIRED or login.drained_or_held(exc))):
            # ruleid: feature-front-door-no-token
            return login.launch_token(binary, args, environ, report, forced=forced)
        if forced or (front and str(exc) == native_login.EXPIRED):
            # ruleid: feature-front-door-no-token
            return login.launch_token(binary, args, environ, report, forced=forced)
        if front and login.drained_or_held(exc):
            # ruleid: feature-front-door-no-token
            return login.launch_token(binary, args, environ, report)
        if forced:
            # ruleid: feature-front-door-no-token
            return login.launch_token(binary, args, environ, report)
        raise


class BadRuntime:
    # ruleid: feature-front-door-runtime-check
    def spawn(self, config, lane, name, task):
        route_kind = self._route_kind(lane, task)
        return route_kind

    # ruleid: feature-front-door-runtime-check
    def resume(self, config, agent, text):
        return self._launch(config, agent, text)


class GoodRuntime:
    # ok: feature-front-door-runtime-check
    def spawn(self, config, lane, name, task):
        forced = front_door_route.check(profile, title, [])
        route_kind = self._route_kind(lane, task, forced)
        route = forced or ["--route", "interactive"]
        return route_kind, route

    # ok: feature-front-door-runtime-check
    def resume(self, config, agent, text):
        forced = front_door_route.check(agent.profile, title, [])
        route = forced or ["--route", "interactive"]
        return route


def _agent_command(spec, report, name, agent_args, environ, directory):
    # ruleid: feature-front-door-no-token
    environ["ANTHROPIC_API_KEY"] = credential
    return ["agentihooks", "claude", *agent_args]


class TokenRuntime:
    def spawn(self, config, lane, name, task):
        forced = front_door_route.check(profile, title, [])
        route_kind = self._route_kind(lane, task, forced)
        route = forced or ["--route", "interactive"]
        # ruleid: feature-front-door-no-token
        return launch_token(route_kind, route)

    def resume(self, config, agent, text):
        forced = front_door_route.check(agent.profile, title, [])
        route = forced or ["--route", "interactive"]
        # ruleid: feature-front-door-no-token
        return login.launch_token(binary, route, environ, report)
