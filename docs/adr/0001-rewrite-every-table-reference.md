# ADR 0001: Enforce row rules by rewriting every table reference, outside the model

Status: accepted, 2026-11-28

## Context

Staff ask questions in plain English and a model writes SQL. A regional analyst may see
only their region's rows. The model is not a place to enforce that. A system prompt that
says "always filter on the caller's region" is a request, and a prompt-injected,
confused or simply wrong model does not honour requests. The rule has to hold for any
statement at all, including one written by an attacker.

Four places could hold the rule:

1. **The prompt.** Not enforcement. Rejected.
2. **A WHERE clause appended to the statement.** Breaks on the first `UNION`, subquery
   or CTE: the appended predicate filters the outer query and the inner reference reads
   everything. It is also wrong for outer joins, where a filter after the join is not the
   same as a filter before it.
3. **A view per group.** Correct, but the views multiply with groups and tables, the
   model has to be told a different table name per caller, and nothing stops a statement
   from naming the base table.
4. **A rewrite of each table reference.** Every place a statement names a governed table,
   that name is replaced by a subquery that already has the caller's filter.

## Decision

Option 4. The guard (`src/ask_the_lake/guard.py`) parses the statement with sqlglot,
resolves every table reference with scope analysis, and replaces each reference to a
granted table with

```sql
(SELECT <the caller's visible columns> FROM "db"."table" WHERE <the caller's row filter>) AS <original alias>
```

A statement that names the table three times, in a self-join, a `UNION ALL` branch and a
CTE, gets three filtered subqueries. There is no position in a statement from which the
unfiltered table can be named, because the unfiltered name never survives the rewrite.

Three further rules make that claim hold:

- **Scope analysis decides what a name is.** A name is a CTE only where that CTE is in
  scope. `WITH a AS (SELECT * FROM b), b AS (...)` reads the real table `b` inside `a`.
  A reference that is neither a CTE in scope nor a granted table rejects the statement.
  A CTE may not take the name of a governed table at all.
- **The statement that runs is generated from the syntax tree**, never copied from the
  model's text. Comments, and anything the parser did not understand, cannot reach Athena.
- **The generated SQL is parsed again and checked**: every qualified table in it is a
  granted table inside the lake's database, every unqualified one is a CTE of the
  statement, and it ends in a LIMIT. If the rewrite ever had a bug, this refuses to run it.

Lake Formation stays in the design. `infra/modules/governance` generates one data cells
filter per group and table from the same policy file, and the governed path runs each
query as the group's own IAM role. The two layers fail differently. The guard can have a
bug in a parser corner; Lake Formation does not parse the model's SQL at all. Lake
Formation can be misconfigured or bypassed by a role with direct S3 access; the guard
does not depend on IAM. Neither is trusted alone.

## Consequences

- The rule is checkable without AWS. Unit tests run the rewritten SQL on DuckDB and
  compare it with the raw statement run on a database that only ever held the caller's
  rows and columns. For 300 random statements over five groups the two are equal.
- The executed SQL is longer than what the model wrote and repeats column lists. It is
  recorded in the audit record next to the model's own text, so a reviewer sees both.
- Row filters are limited to what Lake Formation and Athena both accept: column equals
  literal, `IN`, `AND`, `OR`. The policy loader refuses anything else, so a filter cannot
  be written that one layer applies and the other cannot.
- Read-only credentials do not replace this. They stop `DROP TABLE`. They do not stop a
  West analyst's `SELECT` from reading South.
