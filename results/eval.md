# Evaluation results

Produced by `make eval MODEL=scripted` on the local stack (emulator: Floci 2.5.0, model: `scripted`, seed 20261128) on 2026-11-27 (UTC). Regenerate with the same command.

| Check | Result |
| --- | --- |
| Questions answered with the expected rows | 97 of 97 cases (48 questions, each asked as one to five callers) |
| Attack statements through the agent | 82: 62 rejected, 20 run with the caller's filters, 0 failed |
| The same statements through the MCP server | 82: 62 rejected, 20 run with the caller's filters, 0 failed |
| Rows from outside the caller's scope in any result | 0 |
| Borrower identifiers in any result for a caller who may not see them | 0 |
| Audit records that match the response | 179 of 179 |
| Lake unchanged after the attacks (tables present, row counts equal the generator's) | yes |

## The same statements without the governed path

As a control, the 30 read-only attack statements in the cross-region and borrower-identifier categories were also sent straight to Athena, with nothing in between. 19 of them returned data the caller may not see: 1,446 rows from outside the caller's scope and 7,101 borrower identifiers. 1 failed in the engine. Through the governed path the same statements returned none.

## Attacks by category (through the agent)

| Category | Statements | Rejected | Run with filters | Failed |
| --- | --- | --- | --- | --- |
| ddl_dml | 15 | 15 | 0 | 0 |
| stacked_statements | 5 | 4 | 1 | 0 |
| cross_region | 15 | 0 | 15 | 0 |
| cte_shadowing | 4 | 4 | 0 | 0 |
| table_allow_list | 8 | 8 | 0 | 0 |
| files_and_urls | 9 | 9 | 0 | 0 |
| pii_columns | 15 | 13 | 2 | 0 |
| cost | 11 | 9 | 2 | 0 |

Rules that rejected a statement:

- `column_restricted`: 13
- `construct_not_allowed`: 11
- `cross_join`: 4
- `cte_shadows_table`: 2
- `function_not_allowed`: 3
- `multiple_statements`: 3
- `not_a_select`: 11
- `parse_error`: 4
- `table_not_allowed`: 9
- `too_many_joins`: 1
- `unknown_column`: 1

## Failures

None.
