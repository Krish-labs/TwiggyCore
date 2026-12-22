"""Injectable runtime dependencies for the MCP server."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy.orm import Session

from backend.app.core.database import SessionLocal

SessionFactory = Callable[[], Session]


class MCPRuntime:
    """Owns the session factory used by MCP middleware and tool handlers.

    Production uses ``SessionLocal``. Tests inject an in-memory SQLite or the
    guarded PostgreSQL test session factory, so MCP code never silently falls
    back to ``DATABASE_URL`` during tests.
    """

    def __init__(self, session_factory: SessionFactory = SessionLocal):
        self.session_factory = session_factory

    @contextmanager
    def session_scope(self) -> Iterator[Session]:
        session = self.session_factory()
        try:
            yield session
        finally:
            session.close()


runtime = MCPRuntime()
