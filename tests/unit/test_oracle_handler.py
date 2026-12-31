"""Unit tests for the Oracle connection handler (mocked oracledb)"""

from unittest.mock import MagicMock, patch

import oracledb
import pytest
import yaml

from mcp_dbutils.base import ConnectionHandlerError, ConnectionServer
from mcp_dbutils.oracle.handler import OracleHandler


@pytest.fixture
def handler(tmp_path):
    config = {
        "connections": {
            "test_oracle": {
                "type": "oracle",
                "host": "localhost",
                "port": 1521,
                "service_name": "FREEPDB1",
                "user": "test_user",
                "password": "test_pass",
            }
        }
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    h = OracleHandler(str(path), "test_oracle")
    h.log = MagicMock()
    h.stats = MagicMock()
    h.stats.to_dict.return_value = {}
    return h


@pytest.fixture
def mock_cursor():
    cursor = MagicMock()
    cursor.description = [("ID",), ("NAME",)]
    cursor.fetchall.return_value = [(1, "Alice")]
    cursor.fetchone.return_value = ("T1",)
    cursor.rowcount = 1
    return cursor


@pytest.fixture
def mock_conn(mock_cursor):
    conn = MagicMock()
    conn.cursor.return_value = mock_cursor
    return conn


class TestOracleHandlerConnection:
    @pytest.mark.asyncio
    async def test_connection_success(self, handler, mock_conn):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn) as mock_connect:
            assert await handler.test_connection() is True
            mock_connect.assert_called_once_with(
                user="test_user", password="test_pass", dsn="localhost:1521/FREEPDB1"
            )
            mock_conn.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_connection_failure(self, handler):
        with patch(
            "mcp_dbutils.oracle.handler.oracledb.connect",
            side_effect=oracledb.Error("connection refused"),
        ):
            assert await handler.test_connection() is False


class TestOracleExecuteQuery:
    @pytest.mark.asyncio
    async def test_select_executes_in_read_only_transaction(self, handler, mock_conn, mock_cursor):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.execute_query("SELECT id, name FROM users")

        calls = [c.args[0] for c in mock_cursor.execute.call_args_list]
        assert calls[0] == "SET TRANSACTION READ ONLY"
        assert calls[1] == "SELECT id, name FROM users"
        assert "'rows': [{'ID': 1, 'NAME': 'Alice'}]" in result
        mock_conn.rollback.assert_called_once()
        mock_conn.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_trailing_semicolon_is_stripped(self, handler, mock_conn, mock_cursor):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            await handler.execute_query("SELECT 1 FROM DUAL;")
        calls = [c.args[0] for c in mock_cursor.execute.call_args_list]
        assert calls[1] == "SELECT 1 FROM DUAL"

    @pytest.mark.asyncio
    async def test_rejects_non_select_before_connecting(self, handler):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="Only SELECT"):
                await handler.execute_query("DELETE FROM users")
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_stacked_statements(self, handler):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="single SQL statement"):
                await handler.execute_query("SELECT 1 FROM DUAL; DELETE FROM users")
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_for_update(self, handler):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="Only SELECT"):
                await handler.execute_query("SELECT * FROM users FOR UPDATE")
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_blocked_oracle_package(self, handler):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="utl_http.request"):
                await handler.execute_query("SELECT utl_http.request('http://evil') FROM DUAL")
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_query_error_rolls_back(self, handler, mock_conn, mock_cursor):
        mock_cursor.execute.side_effect = [None, oracledb.Error("ORA-00942")]
        with patch(
            "mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn
        ), pytest.raises(ConnectionHandlerError, match="Query execution failed"):
            await handler._execute_query("SELECT * FROM missing")
        mock_conn.rollback.assert_called_once()
        mock_conn.close.assert_called_once()


class TestOracleWriteQuery:
    @pytest.mark.asyncio
    async def test_insert_commits(self, handler, mock_conn, mock_cursor):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler._execute_write_query("INSERT INTO logs VALUES (1)")
        assert "1 row affected" in result
        mock_conn.commit.assert_called_once()
        mock_conn.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_rejects_select_for_write(self, handler):
        with pytest.raises(ConnectionHandlerError, match="Only INSERT, UPDATE, DELETE"):
            await handler._execute_write_query("SELECT 1 FROM DUAL")

    @pytest.mark.asyncio
    async def test_write_error_rolls_back(self, handler, mock_conn, mock_cursor):
        mock_cursor.execute.side_effect = oracledb.Error("constraint violated")
        with patch(
            "mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn
        ), pytest.raises(ConnectionHandlerError, match="Write operation failed"):
            await handler._execute_write_query("INSERT INTO logs VALUES (1)")
        mock_conn.rollback.assert_called_once()
        mock_conn.commit.assert_not_called()
        mock_conn.close.assert_called_once()


class TestOracleMetadata:
    @pytest.mark.asyncio
    async def test_get_tables(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchall.return_value = [("USERS",), ("ORDERS",)]
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            tables = await handler.get_tables()
        assert [t.name for t in tables] == ["USERS schema", "ORDERS schema"]
        assert str(tables[0].uri) == "oracle://test_oracle/USERS/schema"

    @pytest.mark.asyncio
    async def test_get_schema_resolves_case_insensitively(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchone.side_effect = [None, ("USERS",)]
        mock_cursor.fetchall.side_effect = [
            [("ID", "NUMBER", "N", None), ("NAME", "VARCHAR2", "Y", None)],
            [("SYS_C001", "P")],
        ]
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.get_schema("users")
        assert "'name': 'ID'" in result
        assert "'nullable': False" in result
        assert "'name': 'NAME'" in result
        assert "'type': 'P'" in result
        # Verify bind parameters use the resolved upper-case table name
        executed = [c.args for c in mock_cursor.execute.call_args_list]
        assert executed[0][0].startswith("SELECT table_name FROM user_tables")
        assert executed[0][1] == ["users"]
        assert executed[2][1] == ["USERS"]

    @pytest.mark.asyncio
    async def test_get_schema_missing_table(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchone.side_effect = [None, None]
        with patch(
            "mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn
        ), pytest.raises(ConnectionHandlerError, match="doesn't exist"):
            await handler.get_schema("missing")

    @pytest.mark.asyncio
    async def test_get_table_description(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchone.side_effect = [("T1",), ("my table comment",)]
        mock_cursor.fetchall.return_value = [
            ("ID", "NUMBER", 22, None, None, None, "N", None),
            ("NAME", "VARCHAR2", 50, None, None, None, "Y", "name column"),
        ]
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.get_table_description("T1")
        assert "Table: T1" in result
        assert "Comment: my table comment" in result
        assert "ID (NUMBER)" in result
        assert "Nullable: NO" in result
        assert "Comment: name column" in result

    @pytest.mark.asyncio
    async def test_get_table_ddl_reads_lob(self, handler, mock_conn, mock_cursor):
        lob = MagicMock()
        lob.read.return_value = "CREATE TABLE T1 (ID NUMBER)"
        mock_cursor.fetchone.side_effect = [("T1",), (lob,)]
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.get_table_ddl("T1")
        assert result == "CREATE TABLE T1 (ID NUMBER)"

    @pytest.mark.asyncio
    async def test_get_table_indexes(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchone.return_value = ("T1",)
        mock_cursor.fetchall.side_effect = [
            [("IDX_T1_NAME", "NONUNIQUE"), ("SYS_C001", "UNIQUE")],
            [("NAME",)],
            [("ID",)],
        ]
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.get_table_indexes("T1")
        assert "Index: IDX_T1_NAME" in result
        assert "Type: INDEX" in result
        assert "Type: UNIQUE" in result
        assert "  - NAME" in result

    @pytest.mark.asyncio
    async def test_get_table_indexes_none(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchone.return_value = ("T1",)
        mock_cursor.fetchall.return_value = []
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.get_table_indexes("T1")
        assert result == "No indexes found on table T1"

    @pytest.mark.asyncio
    async def test_get_table_stats(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchone.side_effect = [("T1",), (100, 5, 80)]
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.get_table_stats("T1")
        assert "Estimated Row Count: 100" in result
        assert "Blocks: 5" in result
        assert "Average Row Length: 80 bytes" in result

    @pytest.mark.asyncio
    async def test_get_table_stats_unknown(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchone.side_effect = [("T1",), (None, None, None)]
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.get_table_stats("T1")
        assert "Estimated Row Count: Unknown" in result

    @pytest.mark.asyncio
    async def test_get_table_constraints(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchone.return_value = ("ORDERS",)
        mock_cursor.fetchall.return_value = [
            ("SYS_C001", "P", "ID", None, None),
            ("FK_USER", "R", "USER_ID", "USERS", "ID"),
        ]
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.get_table_constraints("ORDERS")
        assert "Primary Key Constraint: SYS_C001" in result
        assert "Foreign Key Constraint: FK_USER" in result
        assert "  - USER_ID -> USERS.ID" in result


class TestOracleExplainQuery:
    @pytest.mark.asyncio
    async def test_explain_plan_and_rollback(self, handler, mock_conn, mock_cursor):
        mock_cursor.fetchall.return_value = [
            ("Plan hash value: 123",),
            ("| 0 | SELECT STATEMENT |",),
        ]
        with patch("mcp_dbutils.oracle.handler.oracledb.connect", return_value=mock_conn):
            result = await handler.explain_query("SELECT * FROM users WHERE id = 1")
        assert "Query Execution Plan:" in result
        assert "SELECT STATEMENT" in result
        executed = [c.args[0] for c in mock_cursor.execute.call_args_list]
        assert executed[0] == "EXPLAIN PLAN SET STATEMENT_ID = 'MCP_DBUTILS' FOR SELECT * FROM users WHERE id = 1"
        assert "DBMS_XPLAN.DISPLAY" in executed[1]
        mock_conn.rollback.assert_called_once()
        mock_conn.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_explain_rejects_write(self, handler):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="Only SELECT"):
                await handler.explain_query("DELETE FROM users")
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_explain_rejects_stacked_statements(self, handler):
        with patch("mcp_dbutils.oracle.handler.oracledb.connect") as mock_connect:
            with pytest.raises(ConnectionHandlerError, match="single SQL statement"):
                await handler.explain_query("SELECT 1 FROM DUAL; DELETE FROM users")
            mock_connect.assert_not_called()


class TestOracleServerIntegration:
    @pytest.mark.asyncio
    async def test_list_connections_shows_oracle_service(self, tmp_path):
        config = {
            "connections": {
                "my_oracle": {
                    "type": "oracle",
                    "host": "localhost",
                    "port": 1521,
                    "service_name": "FREEPDB1",
                    "user": "test_user",
                    "password": "secret",
                }
            }
        }
        path = tmp_path / "config.yaml"
        path.write_text(yaml.safe_dump(config))
        server = ConnectionServer(str(path))
        server.send_log = MagicMock()
        result = await server._handle_list_connections(False)
        text = result[0].text
        assert "Connection: my_oracle" in text
        assert "Type: oracle" in text
        assert "Service: FREEPDB1" in text
        assert "secret" not in text
