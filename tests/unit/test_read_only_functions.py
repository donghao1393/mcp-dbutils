"""Tests for refusing side-effecting functions in read-only queries.

A read-only transaction stops changes to table data, but it does not stop a
SELECT that calls a function with side effects outside that data (terminating
other sessions, server control, file access). These tests cover the guard that
refuses that class of function call in ``dbutils-run-query``.

Regression for the "read-only mode bypass" report (donghao1393/mcp-dbutils#116):
``SELECT pg_terminate_backend(pid)`` starts with "select" and passes the
read-only transaction, so it must be refused by name of its function.
"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_dbutils.base import (
    BLOCKED_FUNCTION_ERROR,
    ConfigurationError,
    ConnectionServer,
    find_blocked_functions,
)


@pytest.fixture
def connection_server():
    with patch("os.path.exists", return_value=True), \
         patch("builtins.open", MagicMock()), \
         patch("yaml.safe_load", return_value={}):
        server = ConnectionServer(config_path="mock_config.yaml")
        server.send_log = MagicMock()
        return server


class TestFindBlockedFunctions:
    """Unit tests for the query scanner."""

    @pytest.mark.parametrize("sql", [
        "SELECT pg_terminate_backend(123)",
        "SELECT PG_TERMINATE_BACKEND(123)",  # case-insensitive
        "SELECT pg_catalog.pg_terminate_backend(123)",  # schema-qualified
        "SELECT * FROM (SELECT pg_terminate_backend(123)) x",  # nested
        "SELECT pg_cancel_backend(123)",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT setval('s', 1)",
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE state='active'",
    ])
    def test_blocked_postgres(self, sql):
        assert find_blocked_functions(sql, "postgres")

    @pytest.mark.parametrize("sql", [
        "SELECT id, v FROM t ORDER BY id",
        "SELECT t.id, u.name FROM t JOIN u ON t.id = u.id",
        "SELECT count(*), max(id), string_agg(v, ',') FROM t",
        "SELECT pg_backend_pid()",  # harmless, used to find own session
        "SELECT pg_sleep(1)",  # costs only time, inside the query's own session
        "SELECT table_name FROM information_schema.tables",
        "SELECT 'pg_terminate_backend(1)' AS note",  # name only inside a literal
        "SELECT 1 -- pg_terminate_backend(1)",  # name only inside a comment
    ])
    def test_allowed_postgres(self, sql):
        assert find_blocked_functions(sql, "postgres") == []

    def test_mysql_and_sqlite(self):
        assert find_blocked_functions("SELECT get_lock('x', 10)", "mysql")
        assert find_blocked_functions("SELECT load_file('/etc/passwd')", "mysql")
        assert find_blocked_functions("SELECT load_extension('x')", "sqlite")
        assert find_blocked_functions("SELECT 1", "mysql") == []

    def test_unknown_db_type_is_not_blocked(self):
        assert find_blocked_functions("SELECT pg_terminate_backend(1)", "oracle") == []


class TestHandleRunQueryGuard:
    """The guard is wired into the run-query choke point for every DB type."""

    def _server_with_handler(self, connection_server, db_type, execute_result="OK"):
        handler = MagicMock()
        handler.db_type = db_type
        handler.execute_query = AsyncMock(return_value=execute_result)

        @asynccontextmanager
        async def fake_get_handler(connection):
            yield handler

        connection_server.get_handler = fake_get_handler
        return handler

    @pytest.mark.asyncio
    async def test_terminate_backend_refused(self, connection_server):
        handler = self._server_with_handler(connection_server, "postgres")
        with pytest.raises(ConfigurationError) as exc:
            await connection_server._handle_run_query(
                "conn", "SELECT pg_terminate_backend(123)"
            )
        assert str(exc.value) == BLOCKED_FUNCTION_ERROR.format(
            function="pg_terminate_backend"
        )
        # The query never reached the database.
        handler.execute_query.assert_not_called()

    @pytest.mark.asyncio
    async def test_normal_select_still_runs(self, connection_server):
        handler = self._server_with_handler(connection_server, "postgres", "rows")
        result = await connection_server._handle_run_query(
            "conn", "SELECT id, v FROM t JOIN u ON t.id = u.id"
        )
        assert result[0].text == "rows"
        handler.execute_query.assert_awaited_once()
