# ADR 0003: A caller has exactly one data group

Status: accepted, 2026-11-28

## Context

A caller's token carries a list of groups. The policy file defines data groups
(`analysts-west`, `finance`, `compliance`, ...), each with a row filter, a set of tables
and the column classes it may see. Real directories put people in many groups, so the
question is what a caller in two data groups may see.

The natural answer is the union. It is also where the two enforcement layers stop
agreeing. A union of (West rows, no identifiers) and (all rows, with identifiers) is a
set of cells, not one row filter and one column list. The SQL rewrite could express it
with per-column `CASE` expressions. Lake Formation evaluates grants per IAM principal,
and Athena runs a query as one principal, so the second layer would need a role per
combination of groups.

A precedence order ("the first listed group wins") keeps both layers simple, but a West
and South analyst would silently get West only. A silently incomplete total is the worst
kind of wrong answer.

## Decision

A caller must belong to exactly one data group.

- Groups in the token that the policy file does not define (`employees`) are ignored.
- No data group: HTTP 403, and `run_query` rejects with `no_data_group`.
- Two or more data groups: the same refusal, with the group names in the message.

Someone who really needs two regions gets a group that says so, with its own row filter
(`region IN ('West', 'South')`), its own Lake Formation filters and its own query role.
The entitlement is then visible in one file and reviewed like any other change.

Each data group has one IAM query role (`infra/modules/governance`). The governed path
assumes the role of the caller's group, with the caller's subject as the session name,
before calling Athena. The agent's own role has no Athena or S3 access to the lake.

## Consequences

- The local rewrite and the Lake Formation filter for a caller are generated from the
  same policy entry and mean the same thing. There is no combination logic to get wrong.
- CloudTrail shows which group's role ran each query and, in the session name, for whom.
- Onboarding has one more rule: assigning a second data group to a person locks them out
  until it is resolved. That is deliberate. It surfaces as a clear 403 rather than as
  numbers that are quietly narrower or wider than expected.
- The number of roles and filters grows with groups times tables (26 filters for the six
  groups and five tables here). Terraform generates them; nobody writes them by hand.
