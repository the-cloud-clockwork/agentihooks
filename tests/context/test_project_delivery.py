from hooks.context import project_identity, project_sessions


def test_project_sessions_keeps_the_real_resolver():
    assert project_sessions.resolve_project is project_identity.resolve_project
