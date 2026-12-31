# Security Policy

## Supported Versions

| Version  | Supported |
|----------|-----------|
| 1.0.6+   | ✅ |
| <= 1.0.5 | ❌ (affected by published security advisories) |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue to report a security vulnerability.

Use GitHub's private vulnerability reporting:

1. Go to the repository's **Security** tab.
2. Click **Report a vulnerability** (direct link:
   <https://github.com/donghao1393/mcp-dbutils/security/advisories/new>).
3. Include the affected version, reproduction steps (a minimal proof of concept
   if possible), impact, and any suggested fix.

We aim to acknowledge reports within 3 business days. We will work with you on
the fix, publish a security advisory with the patched release, and credit
reporters who wish to be credited. Please keep the report private until an
advisory is published.

## Security Model

MCP Database Utilities sits between an AI client and your databases. Its
controls are layered:

- **Read-only by default**: `dbutils-run-query`, `dbutils-explain-query`, and
  `dbutils-analyze-query` parse the SQL with `sqlglot` and accept exactly one
  read-only statement. Multi-statement input, non-SELECT statements, locking
  reads, `SELECT ... INTO`, and side-effecting functions (for example
  `pg_terminate_backend`, `pg_read_file`, `load_file`, `load_extension`) are
  rejected before reaching the database.
- **Opt-in write operations**: `dbutils-execute-write` is disabled unless the
  connection sets `writable: true`. It requires the `CONFIRM_WRITE`
  confirmation string, enforces table-level `write_permissions` derived from
  the parsed statement, and writes an audit log entry for every operation.
- **Defense in depth in handlers**: PostgreSQL read queries run with
  `default_transaction_read_only=on` and `BEGIN TRANSACTION READ ONLY`; MySQL
  read queries use `SET TRANSACTION READ ONLY`; SQLite read queries enable
  `PRAGMA query_only = ON`. Table and column identifiers are validated against
  the database catalog and safely quoted.
- **Least-privilege accounts**: the strongest boundary is the database itself.
  For read-only connections, use a database account that only has `SELECT`
  privileges on the tables it needs. Application-level validation is an
  additional layer, not a substitute for database permissions.
- **Credential handling**: database credentials stay in the local YAML
  configuration file and are never sent to the AI model.

## Scope

In scope: bypassing the read-only guarantee, bypassing write permissions or
confirmation, SQL injection through tool arguments, audit log tampering, and
credential disclosure through the MCP interface.

Out of scope: actions taken by a database account that genuinely has the
privileges for them beyond what the tool's controls promise, vulnerabilities in
the database servers themselves, and social engineering of the user.
