"""Oracle connection handler implementation"""

import mcp.types as types
import oracledb

from ..base import ConnectionHandler, ConnectionHandlerError
from ..sql_guard import SQLValidationError, validate_read_only_sql
from .config import OracleConfig

# 常量定义
COLUMNS_HEADER = "Columns:"


class OracleHandler(ConnectionHandler):
    @property
    def db_type(self) -> str:
        return 'oracle'

    def __init__(self, config_path: str, connection: str, debug: bool = False):
        """Initialize Oracle handler

        Args:
            config_path: Path to configuration file
            connection: Database connection name
            debug: Enable debug mode
        """
        super().__init__(config_path, connection, debug)
        self.config = OracleConfig.from_yaml(config_path, connection)
        masked_params = self.config.get_masked_connection_info()
        self.log("debug", f"Configuring connection with parameters: {masked_params}")

    @staticmethod
    def _strip_trailing_semicolon(sql: str) -> str:
        sql = sql.strip()
        if sql.endswith(';'):
            sql = sql[:-1].rstrip()
        return sql

    @staticmethod
    def _close(cursor, conn) -> None:
        if cursor:
            try:
                cursor.close()
            except Exception:
                pass
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    def _connect(self):
        return oracledb.connect(**self.config.get_connection_params())

    def _resolve_table_name(self, cur, table_name: str) -> str:
        """Resolve a table name against USER_TABLES (exact match, then upper-case)."""
        cur.execute(
            "SELECT table_name FROM user_tables WHERE table_name = :1",
            [table_name],
        )
        row = cur.fetchone()
        if row:
            return row[0]
        upper = table_name.upper()
        if upper != table_name:
            cur.execute(
                "SELECT table_name FROM user_tables WHERE table_name = :1",
                [upper],
            )
            row = cur.fetchone()
            if row:
                return row[0]
        raise ConnectionHandlerError(f"Table '{table_name}' doesn't exist")

    async def get_tables(self) -> list[types.Resource]:
        """Get all table resources"""
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            cur.execute("SELECT table_name FROM user_tables ORDER BY table_name")
            tables = cur.fetchall()
            return [
                types.Resource(
                    uri=f"oracle://{self.connection}/{row[0]}/schema",
                    name=f"{row[0]} schema",
                    mimeType="application/json",
                ) for row in tables
            ]
        except oracledb.Error as e:
            error_msg = f"Failed to get tables: {str(e)}"
            self.stats.record_error(e.__class__.__name__)
            raise ConnectionHandlerError(error_msg) from e
        finally:
            self._close(cur, conn)

    async def get_schema(self, table_name: str) -> str:
        """Get table schema information"""
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            resolved = self._resolve_table_name(cur, table_name)

            cur.execute(
                """
                SELECT column_name, data_type, nullable, data_default
                FROM user_tab_columns
                WHERE table_name = :1
                ORDER BY column_id
                """,
                [resolved],
            )
            columns = cur.fetchall()

            cur.execute(
                """
                SELECT constraint_name, constraint_type
                FROM user_constraints
                WHERE table_name = :1
                ORDER BY constraint_name
                """,
                [resolved],
            )
            constraints = cur.fetchall()

            return str({
                'columns': [{
                    'name': col[0],
                    'type': col[1],
                    'nullable': col[2] == 'Y',
                    'default': col[3],
                    'description': None,
                } for col in columns],
                'constraints': [{
                    'name': con[0],
                    'type': con[1],
                } for con in constraints],
            })
        except oracledb.Error as e:
            error_msg = f"Failed to read table schema: {str(e)}"
            self.stats.record_error(e.__class__.__name__)
            raise ConnectionHandlerError(error_msg) from e
        finally:
            self._close(cur, conn)

    async def _execute_query(self, sql: str) -> str:
        """Execute a single read-only SQL query"""
        try:
            validate_read_only_sql(sql, "oracle")
        except SQLValidationError as e:
            raise ConnectionHandlerError(str(e)) from e

        sql = self._strip_trailing_semicolon(sql)
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(sql)
            columns = [desc[0] for desc in cur.description] if cur.description else []
            rows = [dict(zip(columns, row)) for row in cur.fetchall()]
            return str({
                'type': self.db_type,
                'columns': columns,
                'rows': rows,
                'row_count': len(rows),
            })
        except oracledb.Error as e:
            self.log("error", f"Query error: {str(e)}")
            raise ConnectionHandlerError(
                f"[{self.db_type}] Query execution failed: {str(e)}"
            ) from e
        finally:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            self._close(cur, conn)

    async def _execute_write_query(self, sql: str) -> str:
        """Execute SQL write query"""
        sql = sql.strip()
        sql_upper = sql.upper()
        if not sql_upper.startswith(("INSERT", "UPDATE", "DELETE")):
            raise ConnectionHandlerError(
                "Only INSERT, UPDATE, DELETE statements are allowed for write operations"
            )
        sql = self._strip_trailing_semicolon(sql)

        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            cur.execute(sql)
            affected_rows = cur.rowcount
            conn.commit()
            return (
                f"Write operation executed successfully. {affected_rows} "
                f"row{'s' if affected_rows != 1 else ''} affected."
            )
        except oracledb.Error as e:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            self.log("error", f"Write operation error: {str(e)}")
            raise ConnectionHandlerError(
                f"[{self.db_type}] Write operation failed: {str(e)}"
            ) from e
        finally:
            self._close(cur, conn)

    async def get_table_description(self, table_name: str) -> str:
        """Get detailed table description"""
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            resolved = self._resolve_table_name(cur, table_name)

            cur.execute(
                "SELECT comments FROM user_tab_comments WHERE table_name = :1",
                [resolved],
            )
            table_row = cur.fetchone()
            table_comment = table_row[0] if table_row else None

            cur.execute(
                """
                SELECT
                    c.column_name,
                    c.data_type,
                    c.data_length,
                    c.data_precision,
                    c.data_scale,
                    c.data_default,
                    c.nullable,
                    cc.comments
                FROM user_tab_columns c
                LEFT JOIN user_col_comments cc
                    ON c.table_name = cc.table_name
                    AND c.column_name = cc.column_name
                WHERE c.table_name = :1
                ORDER BY c.column_id
                """,
                [resolved],
            )
            columns = cur.fetchall()

            description = [
                f"Table: {resolved}",
                f"Comment: {table_comment or 'No comment'}\n",
                COLUMNS_HEADER,
            ]

            for col in columns:
                col_info = [
                    f"  {col[0]} ({col[1]})",
                    f"    Nullable: {'YES' if col[6] == 'Y' else 'NO'}",
                    f"    Default: {col[5] or 'None'}",
                ]
                if col[2]:
                    col_info.append(f"    Length: {col[2]}")
                if col[3] is not None:
                    col_info.append(f"    Precision: {col[3]}")
                if col[4] is not None:
                    col_info.append(f"    Scale: {col[4]}")
                if col[7]:
                    col_info.append(f"    Comment: {col[7]}")
                description.extend(col_info)
                description.append("")

            return "\n".join(description)
        except oracledb.Error as e:
            error_msg = f"Failed to get table description: {str(e)}"
            self.stats.record_error(e.__class__.__name__)
            raise ConnectionHandlerError(error_msg) from e
        finally:
            self._close(cur, conn)

    async def get_table_ddl(self, table_name: str) -> str:
        """Get DDL statement for creating table"""
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            resolved = self._resolve_table_name(cur, table_name)
            cur.execute(
                "SELECT DBMS_METADATA.GET_DDL('TABLE', :1) FROM DUAL",
                [resolved],
            )
            row = cur.fetchone()
            if not row or row[0] is None:
                return f"Failed to get DDL for table {resolved}"
            ddl = row[0]
            if hasattr(ddl, "read"):
                ddl = ddl.read()
            return str(ddl)
        except oracledb.Error as e:
            error_msg = f"Failed to get table DDL: {str(e)}"
            self.stats.record_error(e.__class__.__name__)
            raise ConnectionHandlerError(error_msg) from e
        finally:
            self._close(cur, conn)

    async def get_table_indexes(self, table_name: str) -> str:
        """Get index information for table"""
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            resolved = self._resolve_table_name(cur, table_name)

            cur.execute(
                """
                SELECT index_name, uniqueness
                FROM user_indexes
                WHERE table_name = :1
                ORDER BY index_name
                """,
                [resolved],
            )
            indexes = cur.fetchall()

            if not indexes:
                return f"No indexes found on table {resolved}"

            formatted_indexes = [f"Indexes for {resolved}:"]
            for idx in indexes:
                cur.execute(
                    """
                    SELECT column_name
                    FROM user_ind_columns
                    WHERE table_name = :1 AND index_name = :2
                    ORDER BY column_position
                    """,
                    [resolved, idx[0]],
                )
                index_columns = cur.fetchall()
                formatted_indexes.extend([
                    f"\nIndex: {idx[0]}",
                    f"Type: {'UNIQUE' if idx[1] == 'UNIQUE' else 'INDEX'}",
                    COLUMNS_HEADER,
                ])
                for col in index_columns:
                    formatted_indexes.append(f"  - {col[0]}")

            return "\n".join(formatted_indexes)
        except oracledb.Error as e:
            error_msg = f"Failed to get index information: {str(e)}"
            self.stats.record_error(e.__class__.__name__)
            raise ConnectionHandlerError(error_msg) from e
        finally:
            self._close(cur, conn)

    async def get_table_stats(self, table_name: str) -> str:
        """Get table statistics information"""
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            resolved = self._resolve_table_name(cur, table_name)

            cur.execute(
                "SELECT num_rows, blocks, avg_row_len FROM user_tables WHERE table_name = :1",
                [resolved],
            )
            stats = cur.fetchone()
            if not stats:
                return f"No statistics found for table {resolved}"

            def fmt(value, suffix=""):
                if isinstance(value, (int, float)):
                    return f"{value:,}{suffix}"
                return "Unknown"

            return "\n".join([
                f"Table Statistics for {resolved}:",
                f"  Estimated Row Count: {fmt(stats[0])}",
                f"  Blocks: {fmt(stats[1])}",
                f"  Average Row Length: {fmt(stats[2], ' bytes')}",
            ])
        except oracledb.Error as e:
            error_msg = f"Failed to get table statistics: {str(e)}"
            self.stats.record_error(e.__class__.__name__)
            raise ConnectionHandlerError(error_msg) from e
        finally:
            self._close(cur, conn)

    async def get_table_constraints(self, table_name: str) -> str:
        """Get constraint information for table"""
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            resolved = self._resolve_table_name(cur, table_name)

            cur.execute(
                """
                SELECT
                    c.constraint_name,
                    c.constraint_type,
                    cc.column_name,
                    rc.table_name AS referenced_table,
                    rcc.column_name AS referenced_column
                FROM user_constraints c
                JOIN user_cons_columns cc
                    ON c.constraint_name = cc.constraint_name
                LEFT JOIN user_constraints rc
                    ON c.r_constraint_name = rc.constraint_name
                LEFT JOIN user_cons_columns rcc
                    ON rc.constraint_name = rcc.constraint_name
                    AND cc.position = rcc.position
                WHERE c.table_name = :1
                ORDER BY c.constraint_type, c.constraint_name, cc.position
                """,
                [resolved],
            )
            constraints = cur.fetchall()

            if not constraints:
                return f"No constraints found on table {resolved}"

            type_names = {
                'P': 'Primary Key',
                'R': 'Foreign Key',
                'U': 'Unique',
                'C': 'Check',
                'T': 'Trigger',
            }
            output = [f"Constraints for {resolved}:"]
            current_name = None
            for con in constraints:
                if current_name != con[0]:
                    current_name = con[0]
                    output.append(
                        f"\n{type_names.get(con[1], con[1])} Constraint: {con[0]}"
                    )
                    output.append(COLUMNS_HEADER)
                col_line = f"  - {con[2]}"
                if con[3]:
                    col_line += f" -> {con[3]}.{con[4]}" if con[4] else f" -> {con[3]}"
                output.append(col_line)

            return "\n".join(output)
        except oracledb.Error as e:
            error_msg = f"Failed to get constraint information: {str(e)}"
            self.stats.record_error(e.__class__.__name__)
            raise ConnectionHandlerError(error_msg) from e
        finally:
            self._close(cur, conn)

    async def explain_query(self, sql: str) -> str:
        """Get query execution plan"""
        try:
            validate_read_only_sql(sql, "oracle")
        except SQLValidationError as e:
            raise ConnectionHandlerError(str(e)) from e

        sql = self._strip_trailing_semicolon(sql)
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            # EXPLAIN PLAN writes plan rows; they are rolled back in finally.
            cur.execute(f"EXPLAIN PLAN SET STATEMENT_ID = 'MCP_DBUTILS' FOR {sql}")
            cur.execute(
                "SELECT plan_table_output FROM TABLE(DBMS_XPLAN.DISPLAY(NULL, 'MCP_DBUTILS', 'ALL'))"
            )
            rows = cur.fetchall()

            output = [
                "Query Execution Plan:",
                "==================",
                "",
            ]
            output.extend(row[0] for row in rows)
            return "\n".join(output)
        except oracledb.Error as e:
            error_msg = f"Failed to explain query: {str(e)}"
            self.stats.record_error(e.__class__.__name__)
            raise ConnectionHandlerError(error_msg) from e
        finally:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            self._close(cur, conn)

    async def test_connection(self) -> bool:
        """Test database connection"""
        conn = None
        cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM DUAL")
            return True
        except oracledb.Error as e:
            self.log("error", f"Connection test failed: {str(e)}")
            return False
        finally:
            self._close(cur, conn)

    async def cleanup(self):
        """Cleanup resources"""
        self.log("info", f"Final Oracle handler stats: {self.stats.to_dict()}")
        self.log("debug", "Oracle handler cleanup complete")
