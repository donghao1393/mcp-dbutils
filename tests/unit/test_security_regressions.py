"""Security regression tests for the reported advisories.

Covers:
- stacked statements bypassing read-only mode (run-query / explain-query /
  analyze-query / execute-write),
- comment-based table-name spoofing bypassing write_permissions,
- identifier injection in the SQLite and MySQL handlers,
- side-effecting functions in read-only SELECT statements.
"""

import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from mcp_dbutils.base import (
    ConfigurationError,
    ConnectionHandlerError,
    ConnectionServer,
)
from mcp_dbutils.mysql.handler import MySQLHandler
from mcp_dbutils.postgres.handler import PostgreSQLHandler
from mcp_dbutils.sqlite.handler import SQLiteHandler


def _make_server() -> ConnectionServer:
    with patch("mcp_dbutils.base.mcp.server.Server"), \
         patch("mcp_dbutils.base.ConnectionServer._setup_handlers"), \
         patch("mcp_dbutils.base.ConnectionServer._setup_prompts"):
        server = ConnectionServer(config_path="unused.yaml")
    server.send_log = MagicMock()
    return server


def _handler_context(handler):
    @asynccontextmanager
    async def fake_get_handler(connection: str) -> AsyncIterator:
        yield handler

    return fake_get_handler


class TestStackedStatementsRejected:
    @pytest.mark.asyncio
    async def test_run_query_stacked_commit_rejected(self):
        server = _make_server()
        handler = MagicMock()
        handler.db_type = "postgres"
        handler.execute_query = AsyncMock(return_value="rows")
        server.get_handler = _handler_context(handler)

        with pytest.raises(ConfigurationError, match="single SQL statement"):
            await server._handle_run_query(
                "pg", "SELECT 1; COMMIT; DELETE FROM orders; SELECT 'done'"
            )

        handler.execute_query.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_query_blocked_function_rejected(self):
        server = _make_server()
        handler = MagicMock()
        handler.db_type = "postgres"
        handler.execute_query = AsyncMock(return_value="rows")
        server.get_handler = _handler_context(handler)

        with pytest.raises(ConfigurationError, match="pg_terminate_backend"):
            await server._handle_run_query("pg", "SELECT pg_terminate_backend(123)")

        handler.execute_query.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_query_cte_select_allowed(self):
        server = _make_server()
        handler = MagicMock()
        handler.db_type = "postgres"
        handler.execute_query = AsyncMock(return_value="rows")
        server.get_handler = _handler_context(handler)

        result = await server._handle_run_query(
            "pg", "WITH c AS (SELECT 1) SELECT * FROM c"
        )
        assert result[0].text == "rows"

    @pytest.mark.asyncio
    async def test_explain_query_stacked_statement_rejected(self):
        server = _make_server()
        handler = MagicMock()
        handler.db_type = "postgres"
        handler.execute_tool_query = AsyncMock(return_value="plan")
        server.get_handler = _handler_context(handler)

        with pytest.raises(ConfigurationError, match="single SQL statement"):
            await server._handle_explain_query(
                "pg", "DELETE FROM t2; COMMIT; SELECT 1"
            )

        handler.execute_tool_query.assert_not_called()

    @pytest.mark.asyncio
    async def test_explain_query_non_select_rejected(self):
        server = _make_server()
        handler = MagicMock()
        handler.db_type = "postgres"
        handler.execute_tool_query = AsyncMock(return_value="plan")
        server.get_handler = _handler_context(handler)

        with pytest.raises(ConfigurationError, match="Only SELECT"):
            await server._handle_explain_query("pg", "DELETE FROM users")

        handler.execute_tool_query.assert_not_called()

    @pytest.mark.asyncio
    async def test_analyze_query_stacked_statement_rejected(self):
        server = _make_server()
        handler = MagicMock()
        handler.db_type = "postgres"
        handler.explain_query = AsyncMock(return_value="plan")
        handler.execute_query = AsyncMock(return_value="rows")
        server.get_handler = _handler_context(handler)

        with pytest.raises(ConfigurationError, match="single SQL statement"):
            await server._handle_analyze_query(
                "pg", "SELECT 1; DELETE FROM orders WHERE id = 1; COMMIT; SELECT 'done'"
            )

        handler.explain_query.assert_not_called()
        handler.execute_query.assert_not_called()


class TestWritePermissionsCannotBeBypassed:
    WRITE_CONFIG = {
        "type": "postgres",
        "writable": True,
        "write_permissions": {
            "tables": {"logs": {"operations": ["INSERT", "UPDATE", "DELETE"]}},
            "default_policy": "read_only",
        },
    }

    @pytest.mark.asyncio
    async def test_comment_spoofed_table_name_rejected(self):
        server = _make_server()
        server._get_config_or_raise = MagicMock(return_value=self.WRITE_CONFIG)
        handler = MagicMock()
        handler.db_type = "postgres"
        handler.execute_write_query = AsyncMock(return_value="ok")
        server.get_handler = _handler_context(handler)

        sql = "DELETE /* FROM logs */ FROM orders WHERE id = 1"
        with pytest.raises(ConfigurationError, match="ORDERS|orders"):
            await server._handle_execute_write("pg", sql, "CONFIRM_WRITE")

        handler.execute_write_query.assert_not_called()

    @pytest.mark.asyncio
    async def test_stacked_write_rejected(self):
        server = _make_server()
        server._get_config_or_raise = MagicMock(return_value=self.WRITE_CONFIG)
        handler = MagicMock()
        handler.db_type = "postgres"
        handler.execute_write_query = AsyncMock(return_value="ok")
        server.get_handler = _handler_context(handler)

        sql = "INSERT INTO logs VALUES ('hi'); DELETE FROM orders WHERE id = 1"
        with pytest.raises(ConfigurationError, match="single SQL statement"):
            await server._handle_execute_write("pg", sql, "CONFIRM_WRITE")

        handler.execute_write_query.assert_not_called()

    @pytest.mark.asyncio
    async def test_allowed_table_write_still_works(self):
        server = _make_server()
        server._get_config_or_raise = MagicMock(return_value=self.WRITE_CONFIG)
        handler = MagicMock()
        handler.db_type = "postgres"
        handler.execute_write_query = AsyncMock(return_value="1 row affected")
        server.get_handler = _handler_context(handler)

        result = await server._handle_execute_write(
            "pg", "DELETE FROM logs WHERE id = 1", "CONFIRM_WRITE"
        )
        assert result[0].text == "1 row affected"
        handler.execute_write_query.assert_awaited_once()


@pytest.fixture
def sqlite_handler(tmp_path):
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, api_key TEXT);
        CREATE TABLE secrets (id INTEGER PRIMARY KEY, api_key TEXT);
        CREATE TABLE "my table" ("first col" TEXT);
        INSERT INTO users (id, name, api_key) VALUES (1, 'alice', 'sk-user');
        INSERT INTO secrets (id, api_key) VALUES (1, 'sk-secret');
        INSERT INTO "my table" VALUES ('value');
        """
    )
    conn.close()

    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.dump({
        "connections": {
            "test_sqlite": {"type": "sqlite", "path": str(db_path)},
        }
    }))

    handler = SQLiteHandler(str(config_path), "test_sqlite")
    handler.log = MagicMock()
    handler.stats = MagicMock()
    handler.stats.to_dict.return_value = {}
    return handler


class TestSQLiteIdentifierInjection:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", [
        "get_schema",
        "get_table_description",
        "get_table_indexes",
        "get_table_stats",
        "get_table_constraints",
    ])
    async def test_injected_table_name_rejected(self, sqlite_handler, method):
        malicious = "users UNION SELECT api_key FROM secrets--"
        with pytest.raises(ConnectionHandlerError):
            await getattr(sqlite_handler, method)(malicious)

    @pytest.mark.asyncio
    async def test_quoted_identifier_table_works(self, sqlite_handler):
        schema = await sqlite_handler.get_schema("my table")
        assert "first col" in schema

        stats = await sqlite_handler.get_table_stats("my table")
        assert "Row Count: 1" in stats

    @pytest.mark.asyncio
    async def test_get_table_stats_works(self, sqlite_handler):
        stats = await sqlite_handler.get_table_stats("users")
        assert "Row Count: 1" in stats

    @pytest.mark.asyncio
    async def test_explain_rejects_write(self, sqlite_handler):
        with pytest.raises(ConnectionHandlerError, match="Only SELECT"):
            await sqlite_handler.explain_query("DELETE FROM users")

    @pytest.mark.asyncio
    async def test_explain_rejects_stacked(self, sqlite_handler):
        with pytest.raises(ConnectionHandlerError, match="single SQL statement"):
            await sqlite_handler.explain_query("SELECT 1; DELETE FROM users")

    @pytest.mark.asyncio
    async def test_execute_query_rejects_write(self, sqlite_handler):
        with pytest.raises(ConnectionHandlerError, match="Only SELECT"):
            await sqlite_handler.execute_query("DELETE FROM users")

    @pytest.mark.asyncio
    async def test_execute_query_rejects_stacked(self, sqlite_handler):
        with pytest.raises(ConnectionHandlerError, match="single SQL statement"):
            await sqlite_handler.execute_query("SELECT 1; DELETE FROM users")

    @pytest.mark.asyncio
    async def test_execute_query_rejects_blocked_function(self, sqlite_handler):
        with pytest.raises(ConnectionHandlerError, match="load_extension"):
            await sqlite_handler.execute_query("SELECT load_extension('evil')")

    @pytest.mark.asyncio
    async def test_data_unchanged_after_attack_attempts(self, sqlite_handler):
        for sql in [
            "DELETE FROM users",
            "SELECT 1; DELETE FROM users",
            "SELECT writefile('/tmp/x', 'y')",
        ]:
            with pytest.raises(ConnectionHandlerError):
                await sqlite_handler.execute_query(sql)

        rows = await sqlite_handler.execute_query("SELECT COUNT(*) AS n FROM users")
        assert "'n': 1" in rows


class TestMySQLAndPostgresHandlerDefense:
    def _mysql_handler(self):
        with patch("os.path.exists", return_value=True), \
             patch("builtins.open", MagicMock()), \
             patch("yaml.safe_load", return_value={
                 "connections": {
                     "test_mysql": {
                         "type": "mysql",
                         "host": "localhost",
                         "port": 3306,
                         "database": "testdb",
                         "user": "u",
                         "password": "p",
                         "charset": "utf8mb4",
                     }
                 }
             }):
            handler = MySQLHandler("config.yaml", "test_mysql")
        handler.log = MagicMock()
        handler.stats = MagicMock()
        return handler

    @pytest.mark.asyncio
    async def test_mysql_execute_rejects_write_before_connecting(self):
        handler = self._mysql_handler()
        with patch("mysql.connector.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="Only SELECT"):
                await handler._execute_query("DELETE FROM users")
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_mysql_explain_rejects_write_before_connecting(self):
        handler = self._mysql_handler()
        with patch("mysql.connector.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="Only SELECT"):
                await handler.explain_query("DELETE FROM users")
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_mysql_get_table_ddl_quotes_identifier(self):
        handler = self._mysql_handler()
        mock_conn = MagicMock()
        mock_cursor = mock_conn.cursor().__enter__()
        mock_cursor.fetchone.side_effect = [
            {"count": 1},
            {"Create Table": "CREATE TABLE users (id INT)"},
        ]
        with patch("mysql.connector.connect", return_value=mock_conn):
            result = await handler.get_table_ddl("users")
        assert result == "CREATE TABLE users (id INT)"
        mock_cursor.execute.assert_any_call("SHOW CREATE TABLE `users`")

    def _postgres_handler(self):
        with patch("os.path.exists", return_value=True), \
             patch("builtins.open", MagicMock()), \
             patch("yaml.safe_load", return_value={
                 "connections": {
                     "test_pg": {
                         "type": "postgres",
                         "host": "localhost",
                         "port": 5432,
                         "dbname": "testdb",
                         "user": "u",
                         "password": "p",
                     }
                 }
             }):
            handler = PostgreSQLHandler("config.yaml", "test_pg")
        handler.log = MagicMock()
        handler.stats = MagicMock()
        return handler

    @pytest.mark.asyncio
    async def test_postgres_stacked_rejected_before_connecting(self):
        handler = self._postgres_handler()
        with patch("psycopg2.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="single SQL statement"):
                await handler._execute_query("SELECT 1; COMMIT; DELETE FROM users")
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_postgres_read_query_uses_read_only_session_options(self):
        handler = self._postgres_handler()
        mock_conn = MagicMock()
        mock_cursor = mock_conn.cursor().__enter__()
        mock_cursor.fetchall.return_value = [(1,)]
        mock_cursor.description = [("?column?",)]
        with patch("psycopg2.connect", return_value=mock_conn) as mock_connect:
            await handler._execute_query("SELECT 1")

        # Session-level read-only plus explicit read-only transaction
        options = mock_connect.call_args.kwargs.get("options", "")
        assert "default_transaction_read_only=on" in options
        mock_cursor.execute.assert_any_call("BEGIN TRANSACTION READ ONLY")

    @pytest.mark.asyncio
    async def test_postgres_explain_rejects_write_before_connecting(self):
        handler = self._postgres_handler()
        with patch("psycopg2.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="single SQL statement"):
                await handler.explain_query("DELETE FROM users; COMMIT; SELECT 1")
            mock_connect.assert_not_called()
