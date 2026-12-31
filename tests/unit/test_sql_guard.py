"""Tests for the central sqlglot-based SQL guard."""

import pytest

from mcp_dbutils.sql_guard import (
    BLOCKED_FUNCTION_ERROR,
    SELECT_ONLY_ERROR,
    SQLValidationError,
    extract_table_name,
    find_blocked_functions,
    parse_single_statement,
    validate_read_only_sql,
    write_statement_type,
)


class TestParseSingleStatement:
    @pytest.mark.parametrize("dialect", ["postgres", "mysql", "sqlite"])
    @pytest.mark.parametrize("sql", [
        "SELECT 1",
        "SELECT 1;",
        "SELECT 1; ",
        "SELECT 1; -- trailing comment",
        "SELECT * FROM users WHERE name = 'a;b'",
    ])
    def test_single_statement_allowed(self, sql, dialect):
        assert parse_single_statement(sql, dialect) is not None

    @pytest.mark.parametrize("dialect", ["postgres", "mysql", "sqlite"])
    @pytest.mark.parametrize("sql", [
        "SELECT 1; SELECT 2",
        "SELECT 1; DELETE FROM users",
        "SELECT 1; COMMIT; DELETE FROM users; SELECT 'done'",
        "SELECT 1; -- comment\nDELETE FROM users",
        "INSERT INTO logs VALUES ('hi'); DELETE FROM orders",
    ])
    def test_multiple_statements_rejected(self, sql, dialect):
        with pytest.raises(SQLValidationError, match="single SQL statement"):
            parse_single_statement(sql, dialect)

    @pytest.mark.parametrize("sql", ["", "   ", "-- only a comment", "SELECT * FROM"])
    def test_empty_or_invalid_rejected(self, sql):
        with pytest.raises(SQLValidationError):
            parse_single_statement(sql, "postgres")


class TestValidateReadOnlySql:
    @pytest.mark.parametrize("sql", [
        "SELECT 1",
        "SELECT * FROM users",
        "WITH c AS (SELECT 1) SELECT * FROM c",
        "SELECT a FROM t1 UNION SELECT b FROM t2",
        "SELECT count(*) FROM t GROUP BY x",
        "SELECT 1; -- trailing comment",
    ])
    def test_read_only_statements_allowed(self, sql):
        assert validate_read_only_sql(sql, "postgres") is not None

    @pytest.mark.parametrize("sql", [
        "INSERT INTO users VALUES (1)",
        "UPDATE users SET name = 'x'",
        "DELETE FROM users",
        "CREATE TABLE t (x INT)",
        "DROP TABLE users",
        "ALTER TABLE users ADD COLUMN x INT",
        "TRUNCATE TABLE users",
        "COMMIT",
        "BEGIN TRANSACTION",
        "PRAGMA table_info(users)",
    ])
    def test_non_select_rejected(self, sql):
        with pytest.raises(SQLValidationError) as exc:
            validate_read_only_sql(sql, "postgres")
        if not sql.startswith("PRAGMA"):
            assert str(exc.value) == SELECT_ONLY_ERROR

    def test_cte_with_delete_rejected(self):
        with pytest.raises(SQLValidationError, match="Only SELECT"):
            validate_read_only_sql("WITH c AS (SELECT 1) DELETE FROM users", "postgres")

    @pytest.mark.parametrize("sql,dialect", [
        ("SELECT * INTO new_table FROM users", "postgres"),
        ("SELECT * FROM users FOR UPDATE", "postgres"),
        ("SELECT * FROM users FOR SHARE", "postgres"),
        ("SELECT * FROM users FOR UPDATE", "mysql"),
        ("SELECT * FROM users LOCK IN SHARE MODE", "mysql"),
    ])
    def test_select_with_write_or_lock_clause_rejected(self, sql, dialect):
        with pytest.raises(SQLValidationError, match="Only SELECT"):
            validate_read_only_sql(sql, dialect)

    def test_mysql_into_outfile_rejected(self):
        with pytest.raises(SQLValidationError):
            validate_read_only_sql("SELECT * FROM users INTO OUTFILE '/tmp/x'", "mysql")

    @pytest.mark.parametrize("sql", [
        "SELECT pg_terminate_backend(123)",
        "SELECT PG_TERMINATE_BACKEND(123)",
        "SELECT pg_catalog.pg_terminate_backend(123)",
        "SELECT * FROM (SELECT pg_terminate_backend(123)) x",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT setval('s', 1)",
        "SELECT nextval('s')",
        "SELECT lo_import('/etc/passwd')",
        "SELECT pg_advisory_lock(1)",
    ])
    def test_blocked_postgres_functions_rejected(self, sql):
        with pytest.raises(SQLValidationError) as exc:
            validate_read_only_sql(sql, "postgres")
        assert "not allowed in read-only queries" in str(exc.value)

    def test_blocked_function_error_names_function(self):
        with pytest.raises(SQLValidationError) as exc:
            validate_read_only_sql("SELECT pg_terminate_backend(1)", "postgres")
        assert str(exc.value) == BLOCKED_FUNCTION_ERROR.format(
            function="pg_terminate_backend"
        )

    @pytest.mark.parametrize("sql,dialect", [
        ("SELECT load_file('/etc/passwd')", "mysql"),
        ("SELECT get_lock('x', 10)", "mysql"),
        ("SELECT load_extension('x')", "sqlite"),
        ("SELECT writefile('a', 'b')", "sqlite"),
    ])
    def test_blocked_mysql_sqlite_functions_rejected(self, sql, dialect):
        with pytest.raises(SQLValidationError, match="not allowed in read-only queries"):
            validate_read_only_sql(sql, dialect)

    @pytest.mark.parametrize("sql", [
        "SELECT id, name FROM users ORDER BY id",
        "SELECT t.id, u.name FROM t JOIN u ON t.id = u.id",
        "SELECT count(*) FROM t",
        "SELECT 'pg_terminate_backend(1)' AS note",
        "SELECT 1 -- pg_terminate_backend(1)",
        "SELECT pg_backend_pid()",
    ])
    def test_allowed_selects_not_blocked(self, sql):
        assert validate_read_only_sql(sql, "postgres") is not None

    def test_find_blocked_functions_accepts_sql_or_statement(self):
        stmt = parse_single_statement("SELECT pg_terminate_backend(1)", "postgres")
        assert find_blocked_functions(stmt, "postgres") == ["pg_terminate_backend"]
        assert find_blocked_functions("SELECT 1", "postgres") == []
        assert find_blocked_functions("SELECT pg_terminate_backend(1)", "unknown") == []


class TestExtractTableName:
    def test_insert_update_delete(self):
        assert extract_table_name("INSERT INTO users VALUES (1)") == "USERS"
        assert extract_table_name("UPDATE users SET name = 'x'") == "USERS"
        assert extract_table_name("DELETE FROM users WHERE id = 1") == "USERS"

    def test_insert_with_column_list(self):
        sql = "INSERT INTO users (id, name) SELECT id, name FROM temp_users"
        assert extract_table_name(sql) == "USERS"

    def test_schema_qualified(self):
        assert extract_table_name("INSERT INTO schema.users VALUES (1)") == "SCHEMA.USERS"
        assert extract_table_name("UPDATE public.users SET x = 1") == "PUBLIC.USERS"

    def test_quoted_identifiers(self):
        assert extract_table_name('INSERT INTO "users" VALUES (1)') == "USERS"
        assert extract_table_name("INSERT INTO `users` VALUES (1)", "mysql") == "USERS"
        assert extract_table_name("INSERT INTO [users] VALUES (1)", "sqlite") == "USERS"
        assert extract_table_name('INSERT INTO "table-name" VALUES (1)') == "TABLE-NAME"

    def test_comment_cannot_spoof_target_table(self):
        assert extract_table_name(
            "DELETE /* FROM logs */ FROM orders WHERE id = 1", "postgres"
        ) == "ORDERS"
        assert extract_table_name(
            "DELETE /* FROM logs */ FROM orders WHERE id = 1", "sqlite"
        ) == "ORDERS"
        assert extract_table_name(
            "UPDATE /* INTO logs */ orders SET x = 1", "postgres"
        ) == "ORDERS"
        assert extract_table_name(
            "INSERT /* INTO logs */ INTO orders VALUES (1)", "postgres"
        ) == "ORDERS"
        assert extract_table_name(
            "DELETE FROM orders -- FROM logs\nWHERE id = 1", "postgres"
        ) == "ORDERS"

    def test_delete_subquery_extracts_outer_table(self):
        sql = """
        DELETE FROM users
        WHERE id IN (SELECT user_id FROM inactive_users)
        """
        assert extract_table_name(sql) == "USERS"

    def test_multi_statement_returns_unknown(self):
        assert extract_table_name("INSERT INTO logs VALUES ('x'); DELETE FROM orders") == "unknown_table"

    def test_non_write_or_invalid_returns_unknown(self):
        assert extract_table_name("SELECT * FROM users") == "unknown_table"
        assert extract_table_name("UNKNOWN STATEMENT") == "unknown_table"


class TestWriteStatementType:
    @pytest.mark.parametrize("sql,expected", [
        ("INSERT INTO t VALUES (1)", "INSERT"),
        ("UPDATE t SET x = 1", "UPDATE"),
        ("DELETE FROM t", "DELETE"),
        ("WITH c AS (SELECT 1) DELETE FROM t", "DELETE"),
        ("SELECT * FROM t", None),
        ("DROP TABLE t", None),
    ])
    def test_statement_type(self, sql, expected):
        stmt = parse_single_statement(sql)
        assert write_statement_type(stmt) == expected

class TestOracleDialect:
    @pytest.mark.parametrize("sql", [
        "SELECT 1 FROM dual",
        "SELECT * FROM users",
        "WITH c AS (SELECT 1 FROM dual) SELECT * FROM c",
        "SELECT a FROM t1 UNION SELECT b FROM t2",
        "SELECT 'utl_http.request(1)' FROM dual",
        "SELECT 1 FROM dual -- utl_http.request(1)",
        "SELECT DBMS_XPLAN.DISPLAY(NULL, NULL, 'ALL') FROM dual",
    ])
    def test_oracle_read_only_allowed(self, sql):
        assert validate_read_only_sql(sql, "oracle") is not None

    @pytest.mark.parametrize("sql", [
        "INSERT INTO t (a) VALUES (1)",
        "UPDATE t SET a = 1",
        "DELETE FROM t",
        "DROP TABLE t",
        "SELECT * FROM t FOR UPDATE",
        "SELECT 1 FROM dual; DELETE FROM t",
    ])
    def test_oracle_non_read_only_rejected(self, sql):
        with pytest.raises(SQLValidationError):
            validate_read_only_sql(sql, "oracle")

    @pytest.mark.parametrize("sql,expected", [
        ("SELECT utl_http.request('http://evil') FROM dual", "utl_http.request"),
        ("SELECT utl_file.fopen('DIR', 'f', 'r') FROM dual", "utl_file.fopen"),
        ("SELECT utl_inaddr.get_host_address('evil') FROM dual", "utl_inaddr.get_host_address"),
        ("SELECT dbms_scheduler.create_job('x') FROM dual", "dbms_scheduler.create_job"),
        ("SELECT dbms_lock.sleep(10) FROM dual", "dbms_lock.sleep"),
        ("SELECT dbms_pipe.pack_message('x') FROM dual", "dbms_pipe.pack_message"),
        ("SELECT sys.utl_http.request('http://evil') FROM dual", "utl_http.request"),
        ("SELECT seq.nextval FROM dual", "seq.nextval"),
    ])
    def test_oracle_blocked_functions(self, sql, expected):
        with pytest.raises(SQLValidationError) as exc:
            validate_read_only_sql(sql, "oracle")
        assert expected in str(exc.value)

    def test_oracle_write_table_extraction(self):
        assert extract_table_name("INSERT INTO users (id) VALUES (1)", "oracle") == "USERS"
        assert extract_table_name(
            "DELETE /* FROM logs */ FROM orders", "oracle"
        ) == "ORDERS"
        assert extract_table_name("UPDATE users SET name = 'x'", "oracle") == "USERS"
