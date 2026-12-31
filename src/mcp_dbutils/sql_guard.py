"""Central SQL validation helpers backed by sqlglot.

All SQL text received from MCP tool arguments goes through these helpers so the
read-only contract and table-level write permissions never depend on naive
string prefix/``split()`` checks. Parsing the statement into an AST lets us:

- reject multi-statement input (``SELECT 1; COMMIT; DELETE ...``),
- restrict read-only tools to a single read-only statement,
- refuse side-effecting functions called from a ``SELECT`` (e.g.
  ``pg_terminate_backend``),
- extract the real target table of a write statement, ignoring comments.
"""

from typing import Iterable, List, Optional, Union

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

# Connection type -> sqlglot dialect. Unknown types fall back to sqlglot's
# generic dialect (None), which keeps mocked handlers in tests working.
DIALECTS = {
    "postgres": "postgres",
    "postgresql": "postgres",
    "mysql": "mysql",
    "sqlite": "sqlite",
    "oracle": "oracle",
}

SELECT_ONLY_ERROR = "Only SELECT queries are supported for security reasons"
MULTIPLE_STATEMENTS_ERROR = (
    "Only a single SQL statement is allowed for security reasons"
)
INVALID_SQL_ERROR = "Invalid SQL query: {error}"
BLOCKED_FUNCTION_ERROR = (
    "Query rejected: function '{function}' is not allowed in read-only queries "
    "because it can affect the server or other sessions."
)

# A read-only transaction stops changes to table data, but it does not stop a
# SELECT that calls a function with side effects outside that data: terminating
# other sessions, changing server state, taking locks, or reading and writing
# files on the server. These functions are refused regardless of the "SELECT ..."
# prefix. This is a defense-in-depth list; the primary protection is still a
# least-privilege database account.
BLOCKED_SELECT_FUNCTIONS = {
    "postgres": frozenset({
        # Signalling other backends (denial of service, session disruption)
        "pg_terminate_backend", "pg_cancel_backend",
        # Locks that make other sessions wait
        "pg_advisory_lock", "pg_advisory_lock_shared",
        "pg_advisory_xact_lock", "pg_advisory_xact_lock_shared",
        "pg_try_advisory_lock", "pg_try_advisory_lock_shared",
        "pg_try_advisory_xact_lock", "pg_try_advisory_xact_lock_shared",
        "pg_advisory_unlock", "pg_advisory_unlock_all", "pg_advisory_unlock_shared",
        # Server and replication control
        "pg_reload_conf", "pg_rotate_logfile", "pg_logfile_rotate", "pg_promote",
        "pg_switch_wal", "pg_switch_xlog", "pg_create_restore_point",
        "pg_log_backend_memory_contexts",
        "pg_start_backup", "pg_stop_backup", "pg_backup_start", "pg_backup_stop",
        "pg_create_physical_replication_slot", "pg_drop_replication_slot",
        "pg_create_logical_replication_slot",
        # Reading and writing files / large objects on the server
        "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file",
        "pg_ls_logdir", "pg_ls_waldir", "pg_ls_archive_statusdir", "pg_ls_tmpdir",
        "lo_import", "lo_export", "lo_put", "lo_from_bytea", "lo_create", "lo_unlink",
        # Changing sequences (allowed inside a read-only transaction)
        "setval", "nextval",
        # Changing session configuration or talking to other servers
        "set_config", "dblink", "dblink_exec", "dblink_connect",
        # Resetting statistics
        "pg_stat_reset", "pg_stat_reset_shared", "pg_stat_reset_single_table_counters",
    }),
    "mysql": frozenset({
        "load_file",
        "get_lock", "release_lock", "release_all_locks",
    }),
    "sqlite": frozenset({
        "load_extension", "readfile", "writefile", "edit", "fts3_tokenizer",
    }),
    # Oracle packages that reach outside the query: network, files, scheduler,
    # locks, queues and Java. Package calls are parsed by sqlglot as a Dot over
    # an Anonymous function, so these names match the package qualifier.
    "oracle": frozenset({
        "utl_http", "utl_file", "utl_smtp", "utl_tcp", "utl_inaddr",
        "utl_mail", "utl_url",
        "dbms_scheduler", "dbms_lock", "dbms_pipe", "dbms_alert", "dbms_aq",
        "dbms_java", "dbms_xdb", "dbms_network_acl_admin",
        "dbms_backup_restore", "dbms_streams", "dbms_session",
    }),
}


class SQLValidationError(ValueError):
    """Raised when SQL input fails a security validation rule."""


def _dialect(db_type: Optional[str]) -> Optional[str]:
    if not db_type:
        return None
    return DIALECTS.get(db_type.lower())


def _parse_statements(sql: str, dialect: Optional[str]) -> List[exp.Expression]:
    try:
        parsed = sqlglot.parse(sql, read=dialect)
    except ParseError as e:
        raise SQLValidationError(INVALID_SQL_ERROR.format(error=str(e))) from e
    # sqlglot may emit None entries for trailing semicolons and explicit
    # ``Semicolon`` nodes when a statement ends with ``; -- comment``.
    return [
        stmt for stmt in parsed
        if stmt is not None and not isinstance(stmt, exp.Semicolon)
    ]


def parse_statements(sql: str, db_type: Optional[str] = None) -> List[exp.Expression]:
    """Parse SQL into a list of statements using the database's dialect."""
    return _parse_statements(sql, _dialect(db_type))


def parse_single_statement(sql: str, db_type: Optional[str] = None) -> exp.Expression:
    """Parse SQL and require exactly one statement.

    Raises:
        SQLValidationError: If the SQL is empty, invalid, or has multiple statements.
    """
    statements = parse_statements(sql, db_type)
    if not statements:
        raise SQLValidationError(INVALID_SQL_ERROR.format(error="empty SQL statement"))
    if len(statements) > 1:
        raise SQLValidationError(MULTIPLE_STATEMENTS_ERROR)
    return statements[0]


def _is_read_only_statement(stmt: exp.Expression) -> bool:
    if not isinstance(stmt, (exp.Select, exp.SetOperation)):
        return False
    # SELECT ... INTO creates/writes a table; FOR UPDATE / FOR SHARE take locks.
    if stmt.args.get("into") is not None:
        return False
    return not stmt.args.get("locks")


def _function_name(func: exp.Func) -> Optional[str]:
    name = func.this if isinstance(func, exp.Anonymous) else func.sql_name()
    return name.lower() if isinstance(name, str) else None


def _dot_parts(expr: exp.Expression) -> List[str]:
    if isinstance(expr, exp.Dot):
        return _dot_parts(expr.this) + _dot_parts(expr.expression)
    if isinstance(expr, exp.Identifier):
        return [expr.name] if expr.name else []
    if isinstance(expr, exp.Column):
        return [part for part in (expr.table, expr.name) if part]
    name = getattr(expr, "name", None)
    return [name] if isinstance(name, str) and name else []


def _package_parts(func: exp.Func) -> List[str]:
    """Return the package/qualifier parts of a qualified function call."""
    parts: List[str] = []
    node: exp.Expression = func
    while isinstance(node.parent, exp.Dot) and node.parent.expression is node:
        parts = _dot_parts(node.parent.this) + parts
        node = node.parent
    return [part.lower() for part in parts]


def find_blocked_functions(
    sql_or_stmt: Union[str, exp.Expression], db_type: Optional[str] = None
) -> List[str]:
    """Return blocked side-effecting function names called in a query.

    Args:
        sql_or_stmt: SQL text or an already parsed sqlglot expression.
        db_type: Database type key into ``BLOCKED_SELECT_FUNCTIONS``.

    Returns:
        list: Blocked function names found in call position (empty if none).
    """
    blocked = BLOCKED_SELECT_FUNCTIONS.get((db_type or "").lower())
    if not blocked:
        return []
    if isinstance(sql_or_stmt, str):
        stmt = parse_single_statement(sql_or_stmt, db_type)
    else:
        stmt = sql_or_stmt
    found: List[str] = []
    for func in stmt.find_all(exp.Func):
        name = _function_name(func)
        if not name:
            continue
        package_parts = _package_parts(func)
        qualified = ".".join(package_parts + [name]) if package_parts else name
        matched = None
        if name in blocked:
            matched = qualified if package_parts else name
        elif any(part in blocked for part in package_parts):
            matched = qualified
        if matched and matched not in found:
            found.append(matched)
    if (db_type or "").lower() == "oracle":
        # Oracle sequence increment uses column syntax (seq.nextval) rather
        # than a function call; it mutates sequence state.
        for col in stmt.find_all(exp.Column):
            if col.name.lower() == "nextval":
                matched = f"{col.table.lower()}.nextval" if col.table else "nextval"
                if matched not in found:
                    found.append(matched)
    return found


def validate_read_only_sql(
    sql: str, db_type: Optional[str] = None
) -> exp.Expression:
    """Validate that ``sql`` is a single read-only statement.

    Raises:
        SQLValidationError: If the SQL is invalid, has multiple statements, is
            not a read-only SELECT, or calls a blocked side-effecting function.
    """
    stmt = parse_single_statement(sql, db_type)
    if not _is_read_only_statement(stmt):
        raise SQLValidationError(SELECT_ONLY_ERROR)
    blocked = find_blocked_functions(stmt, db_type)
    if blocked:
        raise SQLValidationError(BLOCKED_FUNCTION_ERROR.format(function=blocked[0]))
    return stmt


def write_statement_type(stmt: exp.Expression) -> Optional[str]:
    """Return INSERT/UPDATE/DELETE for a write statement, otherwise None."""
    for stmt_cls, name in (
        (exp.Insert, "INSERT"),
        (exp.Update, "UPDATE"),
        (exp.Delete, "DELETE"),
    ):
        if isinstance(stmt, stmt_cls):
            return name
    return None


def extract_table_name_from_statement(stmt: exp.Expression) -> str:
    """Extract the target table of an INSERT/UPDATE/DELETE statement from its AST."""
    target = None
    if isinstance(stmt, exp.Insert):
        target = stmt.this
        if isinstance(target, exp.Schema):
            target = target.this
    elif isinstance(stmt, (exp.Update, exp.Delete)):
        target = stmt.this
    if not isinstance(target, exp.Table):
        return "unknown_table"
    parts = [part for part in (target.catalog, target.db, target.name) if part]
    return ".".join(parts).upper() if parts else "unknown_table"


def extract_table_name(sql: str, db_type: Optional[str] = None) -> str:
    """Extract the target table name from a write statement.

    Comments are ignored because the statement is parsed rather than scanned.
    Returns ``"unknown_table"`` when the SQL is invalid or not a write statement.
    """
    dialect = _dialect(db_type)
    dialects: Iterable[Optional[str]] = (
        [dialect] if dialect else [None, "mysql", "sqlite", "tsql", "postgres"]
    )
    for candidate in dialects:
        try:
            statements = _parse_statements(sql, candidate)
        except SQLValidationError:
            continue
        if len(statements) != 1:
            return "unknown_table"
        return extract_table_name_from_statement(statements[0])
    return "unknown_table"
