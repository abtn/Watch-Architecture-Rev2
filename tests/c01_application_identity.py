"""Small selector for the explicitly gated C-01 application database identity."""

from sqlalchemy.orm import Session, sessionmaker


def resolve_c01_session_factory(request, session_factory, *, enabled: bool):
    """Keep bootstrap default; resolve the app fixture only after explicit opt-in."""
    if not enabled:
        return session_factory
    return request.getfixturevalue("application_session_factory")
