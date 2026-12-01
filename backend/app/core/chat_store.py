"""In-memory chat history storage per session and player with async-safe access."""

import asyncio
from collections import defaultdict
from uuid import UUID


class ChatStore:
    """Async-safe in-memory store for per-session, per-player chat histories.

    Each message is stored with role, content, and an embedding vector. A
    conversation belongs to one session as well as one player, so starting or
    loading another session does not carry the previous game's questions and
    answers into it.

    Attributes:
        _lock: Async lock for thread-safe access.
        _by_session_and_player: Mapping from (session key, player UUID) to a
            list of message dicts.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._by_session_and_player = defaultdict(list)  # (str, UUID) -> List[dict]

    async def append(
        self,
        session_id: str,
        player_id: UUID,
        role: str,
        content: str,
        embedded_content: list[float],
    ) -> None:
        """Append a message to one player's chat history in one session.

        Args:
            session_id: Key of the session the message was sent in.
            player_id: The player's UUID.
            role: Message role ('user' or 'assistant').
            content: The message text content.
            embedded_content: The embedding vector for the message content.
        """
        async with self._lock:
            self._by_session_and_player[session_id, player_id].append(
                {'role': role, 'content': content, 'embedded_content': embedded_content}
            )

    async def history(self, session_id: str, player_id: UUID) -> list[dict]:
        """Return a copy of one player's chat history in one session.

        Args:
            session_id: Key of the session whose conversation is wanted.
            player_id: The player's UUID.

        Returns:
            A list of message dicts (role, content, embedded_content).
        """
        # Nur Kopie rausgeben
        async with self._lock:
            return list(self._by_session_and_player[session_id, player_id])

    async def clear(self, session_id: str, player_id: UUID) -> None:
        """Clear one player's chat history in one session.

        Args:
            session_id: Key of the session to clear the conversation in.
            player_id: The player's UUID.
        """
        async with self._lock:
            self._by_session_and_player[session_id, player_id].clear()

    async def clear_session(self, session_id: str) -> None:
        """Clear every player's chat history in one session.

        Args:
            session_id: Key of the session to clear.
        """
        async with self._lock:
            for key in [key for key in self._by_session_and_player if key[0] == session_id]:
                del self._by_session_and_player[key]

    async def clear_all(self) -> None:
        """Clear all chat histories of all sessions and players."""
        async with self._lock:
            self._by_session_and_player = defaultdict(list)


chat_store = ChatStore()
