# ADR 0004: An allow-list of syntax, one SQL subset, and statements generated from the tree

Status: accepted, 2026-11-28

## Context

The guard has to decide which statements may run. A deny-list ("no DROP, no
information_schema, no read_parquet") is the obvious start and loses to whatever the
list's author did not think of: a table function, a new statement type, a vendor
extension. On the local stack the stakes are easy to see, because the emulator's Athena
is executed by DuckDB. A `DROP TABLE` sent through the Athena API removed the table from
the Glue catalog, `read_parquet('s3://...')` read a Parquet file directly, past the
catalog, and `information_schema.tables` listed every table. All three were tried on the
local stack before the guard existed.

The same statements must also mean the same thing in both engines the project runs on:
Athena's Trino engine in production and DuckDB under the local stack. They do not agree
everywhere. Measured on the local stack: `7 / 2` is `3.5` (Trino: `3`),
`date_add('month', 1, d)` is not accepted, and `DATE_TRUNC('month', d)` returns a
timestamp (Trino: a date).

## Decision

**Allow-list, at the level of syntax tree nodes.** After parsing, every node of the tree
must be one of a fixed set of node types: the structure of a SELECT, comparison and
arithmetic operators, and a short list of functions. A node type the guard has never
heard of rejects the statement. So does an argument it does not expect on a node it
knows: `INTO`, `FOR UPDATE`, `TABLESAMPLE`, `OFFSET`, time travel, a recursive `WITH`.
When the parser learns new syntax, the guard refuses it until someone adds it on purpose.

**Tables are identifiers, never functions.** A `FROM` item whose name is not a plain
identifier is rejected, which covers `read_parquet`, `read_csv`, `TABLE(...)`, `UNNEST`,
`VALUES` and `LATERAL` in one rule.

**Functions are the portable ones.** Aggregates, `COALESCE`, `NULLIF`, `CASE`, `CAST` to
eight scalar types, `ROUND`, string basics, `DATE_TRUNC`, `DATE_DIFF`, `EXTRACT`, `YEAR`,
`QUARTER`, `MONTH`, `DAY`, and ranking and offset window functions. Nothing on the list reads a
file, a URL, an environment variable or engine metadata. Where the engines differ, the
semantic layer's metrics and the gold statements use the form that is the same in both:
`CAST(... AS DOUBLE)` before dividing counts, date literals instead of date arithmetic,
`CAST(DATE_TRUNC(...) AS DATE)`.

**Joins must be joins.** Every join needs an `ON` or `USING`, and an `ON` must equate a
column of one source with a column of another. `CROSS JOIN`, comma joins, `ON 1 = 1` and
`ON a.x = a.x` are rejected. A statement may have at most five joins.

**The statement that runs is generated.** The guard never forwards the model's text. It
generates SQL from the checked tree without comments, sets the LIMIT, and parses its own
output once more (ADR 0001).

## Consequences

- A model will sometimes be refused for something harmless, such as `regexp_like`. The
  refusal names the construct, the model reads it as a tool result and rewrites. Adding a
  function is a one-line change with a test, which is the right amount of friction.
- Parser differentials are closed off. A comment that one engine would end early and
  another would nest never reaches an engine, because comments are not generated.
- The cost of a statement is bounded before it runs: a LIMIT of 200 when none is given
  and 1,000 at most, no unconditioned joins, and a 30-second client-side deadline that
  stops the query. The workgroup's bytes-scanned cutoff bounds what Athena itself will do.
- The allow-list is tied to sqlglot's node types and is pinned to a minor version
  (`sqlglot==30.4.*`). An upgrade runs against 55 rejection cases, the attack set and the
  300-statement equivalence test before it is accepted.
