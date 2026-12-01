"""Identity of the game session the backend is currently running.

The backend hosts one group of players at a time, so it also owns the
identity of the one *active session*. Every new game gets its own key, which
is what keeps one game's transcript, timeline and map apart from another's.

Two identifiers exist per session:

- the **session key** (``session_id`` everywhere else in the code) is what the
  frontend sends and what the in-memory stores are keyed by. It is
  ``draft-<random>`` until the session is saved and ``campaign/session``
  afterwards.
- the **session uid** never changes, not even when the session is saved or
  renamed. Transcript chunks in the vector database are tagged with it, so
  they stay attached to their session without ever being rewritten.

The key-to-uid map and the active key are written to ``data/sessions.json``
after every change. Without that file a restart forgot which uid belonged to
a draft, and recording into the same draft afterwards split it in two.
"""

from __future__ import annotations

import json
import logging
import os
from uuid import uuid4

from app.core.config import settings

logger = logging.getLogger(__name__)

DRAFT_PREFIX = 'draft-'

# Keys older frontends send for "the game that has not been saved yet". They
# are treated as "the active session" so they can never address a shared bucket.
_ACTIVE_ALIASES = frozenset({'', 'unsaved'})

# Tag carried by transcript chunks stored before sessions had identities.
LEGACY_TRANSCRIPT_UID = 'none'

SESSIONS_FILE = 'sessions.json'


class InactiveSessionError(Exception):
    """A write was addressed to a session the backend is not running.

    Attributes:
        requested: The session key the client sent.
        active: The session key the backend is actually running.
    """

    def __init__(self, requested: str, active: str) -> None:
        self.requested = requested
        self.active = active
        super().__init__(
            f'This request is for session {requested!r}, but the backend is running '
            f'session {active!r}. Reload the page to join the active session.'
        )


class SessionRegistry:
    """Tracks the active session and the permanent uid behind every session key.

    Attributes:
        _uids: Mapping from session key to its permanent uid.
        _active_session_id: Key of the session the backend is running.
        _explicit_path: File to store the registry in, ``''`` to keep it in
            memory, or None to take it from the settings on every access.
    """

    def __init__(self, path: str | None = None) -> None:
        self._uids: dict[str, str] = {}
        self._active_session_id = ''
        self._explicit_path = path
        if not self._load():
            self.start_new()

    @property
    def _path(self) -> str:
        """File the registry is stored in.

        Resolved on every access rather than once at import, so that a test
        which points ``backend_root_path`` at a temporary folder does not
        write into the real data directory.
        """
        if self._explicit_path is not None:
            return self._explicit_path
        return os.path.join(settings.backend_root_path, 'data', SESSIONS_FILE)

    @_path.setter
    def _path(self, path: str | None) -> None:
        self._explicit_path = path

    def _load(self) -> bool:
        """Read a previously stored registry.

        Returns:
            True if an active session was restored, False otherwise.
        """
        if not self._path or not os.path.isfile(self._path):
            return False
        try:
            with open(self._path, encoding='utf-8') as f:
                data = json.load(f)
            uids = data.get('uids')
            active = data.get('active_session_id')
            if not isinstance(uids, dict) or not isinstance(active, str) or not active:
                raise ValueError('sessions file has an unexpected shape')
        except (OSError, ValueError) as exc:
            logger.warning('Could not read %s, starting a new session: %s', self._path, exc)
            return False
        self._uids = {str(key): str(value) for key, value in uids.items()}
        self._active_session_id = active
        self._uids.setdefault(active, uuid4().hex)
        logger.info('Restored session registry: active session %s', active)
        return True

    def _save(self) -> None:
        """Write the registry, so a restart keeps every session's uid."""
        if not self._path:
            return
        payload = {'version': 1, 'active_session_id': self._active_session_id, 'uids': self._uids}
        temp_path = f'{self._path}.tmp'
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(temp_path, 'w', encoding='utf-8') as f:
                json.dump(payload, f, indent=2)
            os.replace(temp_path, self._path)
        except OSError as exc:
            # Staying up with an in-memory registry beats failing the request.
            logger.warning('Could not write %s: %s', self._path, exc)

    @property
    def active_session_id(self) -> str:
        """Key of the session the backend is currently running."""
        return self._active_session_id

    def start_new(self) -> str:
        """Begin a brand-new, empty session and make it the active one.

        Returns:
            The key of the new session.
        """
        uid = uuid4().hex
        session_id = f'{DRAFT_PREFIX}{uid[:12]}'
        self._uids[session_id] = uid
        self._active_session_id = session_id
        self._save()
        return session_id

    def activate(self, session_id: str, uid: str | None = None) -> str:
        """Make ``session_id`` the active session (used when a saved session is loaded).

        A uid that already belongs to a different key is not reused: two
        sessions sharing one uid would read each other's transcript chunks.

        Args:
            session_id: Key of the session to activate.
            uid: The session's permanent uid if it is known (read from its
                saved files). A new one is created otherwise.

        Returns:
            The uid the session now has.
        """
        if uid and self.uid_owner(uid) not in (None, session_id):
            logger.info(
                'Session uid %s already belongs to %s; giving %s its own uid',
                uid,
                self.uid_owner(uid),
                session_id,
            )
            uid = None
        resolved_uid = uid or self._uids.get(session_id) or uuid4().hex
        self._uids[session_id] = resolved_uid
        self._active_session_id = session_id
        self._save()
        return resolved_uid

    def resolve(self, session_id: str | None) -> str:
        """Translate a key received from a client into a real session key.

        A missing key and the legacy ``unsaved`` key both mean "the active
        session". Any other key is returned unchanged.
        """
        if session_id is None or session_id.strip() in _ACTIVE_ALIASES:
            return self._active_session_id
        return session_id

    def require_active(self, session_id: str | None) -> str:
        """Resolve a key for a request that writes, refusing a stale one.

        Reads may address any session, but a write has to be meant for the
        session the backend is running. A page left open on an earlier game
        would otherwise record into it.

        Args:
            session_id: The key the client sent.

        Returns:
            The resolved session key, which is the active one.

        Raises:
            InactiveSessionError: If the key is not the active session.
        """
        resolved = self.resolve(session_id)
        if resolved != self._active_session_id:
            raise InactiveSessionError(resolved, self._active_session_id)
        return resolved

    def is_known(self, session_id: str) -> bool:
        """Return whether this key has ever been registered."""
        return session_id in self._uids

    def uid_for(self, session_id: str) -> str:
        """Return the permanent uid of a session.

        A key that was never registered is its own uid, so data stored under
        an arbitrary key still stays separate from every other key.
        """
        return self._uids.get(session_id, session_id)

    def uid_owner(self, uid: str) -> str | None:
        """Return the session key that owns a uid, or None if it is free."""
        for session_id, known_uid in self._uids.items():
            if known_uid == uid:
                return session_id
        return None

    def rename(self, old_session_id: str, new_session_id: str) -> None:
        """Give a session a new key (it was saved or renamed); its uid is kept."""
        if old_session_id == new_session_id:
            return
        self._uids[new_session_id] = self._uids.pop(old_session_id, old_session_id)
        if self._active_session_id == old_session_id:
            self._active_session_id = new_session_id
        self._save()

    def forget(self, session_id: str) -> None:
        """Drop a session key (its saved folder was deleted)."""
        if self._uids.pop(session_id, None) is not None:
            self._save()

    @staticmethod
    def is_draft(session_id: str) -> bool:
        """Return whether a key belongs to a session that has not been saved yet."""
        return session_id.startswith(DRAFT_PREFIX)


session_registry = SessionRegistry()
