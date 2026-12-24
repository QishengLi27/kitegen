"""kitegen.checkpoint -- State persistence for graph execution.

Default: MemorySaver (in-memory dict, sessions lost on restart).
Optional: PostgresSaver (~40 lines of SQL, add yourself).

Interface:
    class Checkpointer:
        async def save(self, state: dict, thread_id: str) -> None: ...
        async def load(self, thread_id: str) -> dict | None: ...
"""

from __future__ import annotations

import json


class Checkpointer:
    """Abstract interface for state persistence."""

    async def save(self, state: dict, thread_id: str) -> None:
        """Persist ``state`` under ``thread_id``, overwriting any prior checkpoint."""
        raise NotImplementedError

    async def load(self, thread_id: str) -> dict | None:
        """Return the checkpoint for ``thread_id``, or None if none exists."""
        raise NotImplementedError


class MemorySaver(Checkpointer):
    """Store state in an in-memory dict. Lost on process restart."""

    def __init__(self) -> None:
        """Create an empty in-memory store."""
        self._store: dict[str, dict] = {}

    async def save(self, state: dict, thread_id: str) -> None:
        """Store a shallow copy of ``state`` under ``thread_id``."""
        self._store[thread_id] = dict(state)

    async def load(self, thread_id: str) -> dict | None:
        """Return a copy of the stored state, or None if never saved."""
        saved = self._store.get(thread_id)
        return dict(saved) if saved else None


class PostgresSaver(Checkpointer):
    """Store state in PostgreSQL. One row per checkpoint per thread.

    Requires: pip install psycopg

    Table setup (run once):
        CREATE TABLE IF NOT EXISTS kitegen_checkpoints (
            thread_id TEXT PRIMARY KEY,
            state JSONB NOT NULL,
            updated_at TIMESTAMPTZ DEFAULT now()
        );
    """

    def __init__(self, conn_string: str):
        """Connect lazily; ``conn_string`` is any psycopg connection string."""
        self._conn_string = conn_string

    async def save(self, state: dict, thread_id: str) -> None:
        """Upsert the checkpoint row for ``thread_id``."""
        import psycopg

        async with await psycopg.AsyncConnection.connect(self._conn_string) as conn:
            await conn.execute(
                """
                INSERT INTO kitegen_checkpoints (thread_id, state, updated_at)
                VALUES (%s, %s, now())
                ON CONFLICT (thread_id) DO UPDATE
                SET state = EXCLUDED.state, updated_at = now()
                """,
                (thread_id, json.dumps(state)),
            )

    async def load(self, thread_id: str) -> dict | None:
        """Fetch the checkpoint row for ``thread_id``, or None if absent."""
        import psycopg

        async with await psycopg.AsyncConnection.connect(self._conn_string) as conn:
            cur = await conn.execute(
                "SELECT state FROM kitegen_checkpoints WHERE thread_id = %s",
                (thread_id,),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        # psycopg3 parses JSONB into Python objects by default; a text
        # column or a disabled loader comes back as str
        state = row[0]
        return state if isinstance(state, dict) else json.loads(state)
