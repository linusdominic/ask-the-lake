# ADR 0002: `SELECT *` is allowed, and restricted columns are absent rather than detected

Status: accepted, 2026-11-28

## Context

Borrower identifiers (name, email, phone, social security number, date of birth, street
address) are visible to one group. Everyone else must not get them through any route:
named directly, behind an alias, inside an expression or aggregate, in a `WHERE`,
`ORDER BY`, `GROUP BY` or join condition, through a derived table or CTE, or through
`SELECT *`.

Two choices had to be made.

**What to do with `*`.** Rejecting it is simple and safe, but models write `SELECT *`
constantly, analysts expect it to work, and a refusal costs a model turn. Expanding it
means someone has to decide what it expands to.

**How to keep restricted columns out.** One way is detection: walk the statement, find
references to restricted columns, reject. Detection has to be right about every syntactic
position a column can appear in, and about every way a name can be hidden (quoting, case,
aliases of aliases, a star inside a subquery three levels down).

## Decision

Restricted columns are removed by construction, and `*` is allowed.

Each table reference becomes a subquery that lists the caller's visible columns
explicitly (ADR 0001). The list comes from the policy file and the semantic layer's
catalog, not from the engine and not from the model. So:

- `SELECT * FROM borrowers` expands, in the engine, over a subquery that has six columns
  for a regional analyst and thirteen for compliance. The star cannot reach a column the
  subquery does not produce.
- A statement that names a restricted column refers to something that does not exist in
  its own scope.

Detection is still done, as a second check and for a clear message. After the rewrite
the guard runs sqlglot's column qualification over the statement with validation on.
Every column must resolve against what the governed subqueries expose. An unresolved
column that is one of the table's restricted columns rejects the statement as
`column_restricted`; any other unresolved column as `unknown_column`. If qualification
fails for a reason the guard does not recognise, the statement is rejected.

Restricted columns are refused, not masked. A masked value (`***-**-1234`) still answers
some questions about a person, masks differ per column, and Lake Formation's data cells
filters exclude columns rather than mask them. Keeping one behaviour means the policy
file generates both layers without translation.

Predicates count. `SELECT COUNT(*) FROM borrowers WHERE ssn LIKE '000-1%'` selects no
identifier, yet answers a question about one. It is rejected like any other reference.

## Consequences

- The tools tell the truth about the caller's view. `describe_table` lists only visible
  columns and says how many are restricted, so a model is not shown a name it will be
  refused for using.
- A correct static check is not what safety rests on. If column qualification had a
  blind spot, the engine would still fail the statement with "column not found".
- Compliance users get identifiers only for rows their row filter allows, because both
  rules live in the same subquery.
- A column added to a table is visible to every group granted that table unless the
  policy file lists it as restricted. Adding a sensitive column is therefore a change to
  two files, the semantic layer and the policy, reviewed together.
