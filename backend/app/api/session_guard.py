"""Turn a stale session key into an HTTP response.

Read endpoints accept any session key, but anything that writes has to be
meant for the session the backend is running. The frontend reacts to the 409
by reading ``GET /session/current`` and retrying once.
"""

from fastapi import HTTPException, status

from app.domain.session_state import InactiveSessionError, session_registry


def resolve_for_write(session_id: str | None) -> str:
    """Resolve a client's session key for a request that writes.

    Args:
        session_id: The key the client sent, if any.

    Returns:
        The resolved key, which is the active session.

    Raises:
        HTTPException 409: If the key is not the active session.
    """
    try:
        return session_registry.require_active(session_id)
    except InactiveSessionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
