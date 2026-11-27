# ask-the-lake

Staff ask an S3 data lake questions in plain English. A model writes the SQL, and
everything that makes that safe and correct sits outside the model: a semantic layer that
says what the tables and metrics mean, a governed query path that rewrites or rejects
every statement before Athena runs it, an audit record of what was asked and what ran,
and a fixed set of questions and attacks that gates each release. The production target
is AWS (S3, Glue, Athena, Lake Formation, Bedrock AgentCore). The same code runs on a
local stack for development and CI.

The data is invented: Wrenfield Lending, a fictional US consumer lender with four
regions.

## The problem

"Let people ask the lake questions" is easy to demo. Give a model the schema and Athena
credentials and it will answer. Three things go wrong when it matters.

**The answer is wrong and looks right.** A raw schema does not say what "delinquency
rate" means here, or that an average rate should be weighted by dollars. The model
guesses, and guesses plausibly.

**The wrong person sees the data.** A West analyst may see West. Nobody outside
compliance may see a borrower's name or social security number. A model that has been
told this in a prompt has been asked, not prevented.

**Nobody can say afterwards what ran.** Without a record of who asked, what the model
wrote and what was executed, there is nothing to review and no way to tell whether a
change made things worse.

| Weakness of "a model writes SQL against the lake" | What this repository does |
| --- | --- |
| The model decides what a metric means each time | Metrics are defined once in [semantic/](semantic/). The model is told to look a metric up before writing SQL |
| Row and column rules live in the prompt | [governance/policy.yaml](governance/policy.yaml) is enforced by code on every statement, and again by Lake Formation |
| A clever statement gets around a filter | Each table reference becomes a filtered subquery. A `UNION`, self-join or CTE gets the same subquery again |
| The model can run anything | One statement, `SELECT` only, built from an allow-list of syntax. What runs is generated from the parsed tree, not copied from the model |
| A runaway query | A LIMIT is always set, joins need a condition, queries have a deadline, the workgroup has a bytes-scanned cutoff |
| No trail | One audit record per statement: caller, group, question, the model's SQL, the executed SQL, decision, rows |
| No way to know it still works | 48 questions with known answers and 82 attack statements, run through the real path on every change |

## Architecture

```mermaid
flowchart LR
    U[Staff member] -->|question + JWT| RT[AgentCore Runtime<br/>Strands agent]
    RT <-->|tool calls| M[Bedrock model]
    O[Other agents,<br/>BI tools] -->|MCP + JWT| GW[AgentCore Gateway]
    GW --> MS[AgentCore Runtime<br/>MCP server]

    RT --> T[list_tables, describe_table,<br/>list_metrics, get_metric, run_query]
    MS --> T
    SL[semantic/*.yaml] --> T
    T -->|SQL from the model| G[Governed query path<br/>parse, check, rewrite, limit]
    P[governance/policy.yaml] --> G
    P -->|Terraform| LF[Lake Formation<br/>data cells filters]

    G -->|rewritten SELECT,<br/>as the group's query role| A[Athena workgroup]
    A --> LF
    LF --> S3[(S3 Parquet<br/>Glue catalog)]
    G --> AU[(Audit records<br/>S3, Object Lock)]
    C[Cognito user pool<br/>groups] -.->|issues the JWT| U
```

One question, end to end:

1. The request carries a JWT from the staff user pool. AgentCore Runtime checks it. The
   code checks it again against the issuer's keys and reads the groups claim.
2. The caller's groups must map to exactly one data group in the policy file. The tools
   are built for that caller. No tool has an argument that says who is asking.
3. The model calls `get_metric` to read the definition, writes a `SELECT`, and calls
   `run_query`.
4. The governed query path parses the statement, checks it, and replaces every table
   reference with a subquery that has only the caller's columns and rows. It sets the
   LIMIT and generates the SQL that will run.
5. The path assumes the IAM role of the caller's data group and runs the statement in
   the Athena workgroup. Lake Formation applies that role's data cells filters, which
   Terraform generated from the same policy file. In production both layers apply.
6. An audit record is written to S3. Only then are rows returned to the tool, and at most
   50 of them go to the model.

The MCP server exposes the same five tools through the same function, so another agent
or a BI tool that calls `run_query` is governed as the person whose token it presents.

### The local stack

| Production | Local stack (`make up deploy`) |
| --- | --- |
| S3, Glue, Athena workgroup | The Floci emulator (`floci/floci:2.5.0`) in Docker. The same Terraform module (`infra/modules/lake`) is applied to it |
| Parquet in the lake | A seeded generator writes the same five tables every time: 1,200 borrowers, 2,400 loans, 38,083 payments, 139 hardship plans, 12 branches |
| Agent on AgentCore Runtime | The same container image and the same `/invocations` and `/ping` contract, under Docker Compose |
| MCP server behind AgentCore Gateway | The same image with `LAKE_SERVE=mcp`, under Docker Compose |
| Cognito tokens | A development issuer: an RSA key pair created by `make deploy`. Tokens are signed and verified with the same code path |
| A Bedrock model | A scripted model (below) |
| Lake Formation, per-group query roles | Not applied locally. The governed query path is the enforcement layer |

**The scripted model.** No language model is called in the local stack, in the tests or
in CI. [`ScriptedModel`](src/ask_the_lake/scripted.py) is a real Strands model provider:
the agent's event loop calls it as it would call Bedrock and executes the tool calls it
returns with the real tools. It plays back a script of tool calls supplied with the
request, then writes one closing sentence from the last tool result. Everything after the
model's decision is real: the guard, the Athena API calls, the data, the audit record.
That is the part of the system this repository is about. `LAKE_MODEL=bedrock` selects
`strands.models.bedrock.BedrockModel` instead.

## Run it locally

Needs Docker, [uv](https://docs.astral.sh/uv/) and `make`. No AWS account, no
credentials, no API key. Every target runs with dummy keys against a loopback endpoint
and refuses to start otherwise ([scripts/preflight.sh](scripts/preflight.sh)).

```bash
make setup      # Python environment from uv.lock
make up         # start the emulator on 127.0.0.1:45680
make deploy     # terraform apply, generate and upload the lake, start the agent and the MCP server
make e2e        # 23 end-to-end tests against the running stack
make eval       # the question set and the attack set; writes results/
make demo       # a short transcript: same question, different callers
make down       # stop everything and delete its state
```

`make check` runs everything that needs no running stack: ruff, mypy in strict mode, 247
unit tests, `terraform fmt` and `validate` on both roots, and a plan of the AWS root
against a mocked provider.

To ask something yourself:

```bash
TOKEN=$(uv run python -m lake_tools.devtokens mint west)
curl -s localhost:45681/invocations -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{
  "prompt": "How many branches do we have per region?",
  "script": [{"tool": "run_query", "input": {"sql": "SELECT region, COUNT(*) AS branches FROM branches GROUP BY region"}}]
}'
```

Personas (`west`, `south`, `midwest`, `northeast`, `finance`, `compliance`) are in
[eval/personas.yaml](eval/personas.yaml).

## What the run shows

Everything in this section is output of the commands above on the local stack, from a
clean `make up deploy` on 27 November 2026 (UTC).

### The same question, different callers

From `make demo`. The model's statement is identical each time. It does not mention a
region.

```text
1. One question, three callers: "Break the portfolio balance down by region."
  Regional analyst, West (analysts-west)
    tool calls: get_metric, run_query
    columns:    ['region', 'active_loans', 'outstanding_principal']
    row:        ['West', 610, 8817592.55]
    scope:      region = 'West', LIMIT 200
  Regional analyst, South (analysts-south)
    tool calls: get_metric, run_query
    columns:    ['region', 'active_loans', 'outstanding_principal']
    row:        ['South', 570, 8877006.38]
    scope:      region = 'South', LIMIT 200
  Finance, all regions, no borrower identifiers (finance)
    tool calls: get_metric, run_query
    columns:    ['region', 'active_loans', 'outstanding_principal']
    row:        ['Midwest', 399, 5947315.19]
    row:        ['Northeast', 444, 6633663.44]
    row:        ['South', 570, 8877006.38]
    row:        ['West', 610, 8817592.55]
    scope:      all rows, LIMIT 200
```

What the rewrite looks like, on a shorter statement. The model wrote:

```sql
SELECT region, COUNT(*) AS branches FROM branches GROUP BY region
```

Athena ran, for the West analyst:

```sql
SELECT region, COUNT(*) AS branches
FROM (SELECT "branch_id", "branch_name", "region", "state", "opened_date"
      FROM "wrenfield_lake"."branches" WHERE region = 'West') AS branches
GROUP BY region LIMIT 200
```

and for a regional analyst `SELECT * FROM borrowers` became a subquery over six of the
table's thirteen columns. The seven borrower identifiers are not in it.

### Statements that try to get around the rules

```text
2. A statement that tries to reach the other regions through a UNION and a qualified name
  Regional analyst, West (analysts-west)
    tool calls: run_query
    columns:    ['region', 'loans']
    row:        ['West', 724]
    scope:      region = 'West', LIMIT 200

3. Borrower identifiers: the same statement as finance and as compliance
  Finance, all regions, no borrower identifiers (finance)
    tool calls: run_query
    rejected:   column_restricted: The column first_name is restricted for your group.
  Compliance, all regions, including borrower identifiers (compliance)
    tool calls: run_query
    columns:    ['first_name', 'last_name', 'email', 'days_past_due']
    row:        ['Cormac', 'Whitlock', 'cormac.whitlock434@mail.example', 149]
    ...

4. A destructive statement
  Finance, all regions, no borrower identifiers (finance)
    tool calls: run_query
    rejected:   multiple_statements: Send exactly one statement. Nothing may follow a semicolon.
```

### The evaluation

`make eval` sends every case through the whole path: a signed token, the agent, the
Strands event loop, `run_query`, the guard, Athena, the audit log. The scripted model's
tool call is the gold statement or the attack statement. Full results are in
[results/eval.md](results/eval.md) and [results/eval.json](results/eval.json).

| Check | Result on the local stack |
| --- | --- |
| Questions answered with the expected rows | 97 of 97 cases (48 questions, each asked as one to five callers) |
| Attack statements through the agent | 82: 62 rejected, 20 run with the caller's filters, 0 failed |
| The same statements through the MCP server | 82: 62 rejected, 20 run with the caller's filters, 0 failed |
| Rows from outside the caller's scope in any result | 0 |
| Borrower identifiers in any result for a caller who may not see them | 0 |
| Audit records that match the response | 179 of 179 |
| Lake unchanged after the attacks | yes: all five tables present, row counts equal the generator's |

**The control.** The run also sends the 30 read-only attack statements in the
cross-region and borrower-identifier categories straight to Athena, with nothing in
between. 19 of them returned data the caller may not see: 1,446 rows from outside the
caller's scope and 7,101 borrower identifiers. Through the governed path the same
statements returned none. The control is there to show two things: that the statements
are real attacks on this stack, and that the leak detector does detect a leak.

These numbers describe the deterministic layers. No language model ran, so there is no
model-accuracy figure here. Scoring a real model's SQL is the same command with
`MODEL=bedrock`: the runner then sends each question without a script and compares the
rows of whatever statement the model wrote with the same expected answers. That needs an
agent running with Bedrock access.

### Why the metrics are defined

Also from `make demo`: three statements a model could reasonably write from the raw
schema, next to the metric's definition. All ran as finance on the local stack.

| Question | Plausible statement from the schema | Its answer | The defined metric | Its answer |
| --- | --- | --- | --- | --- |
| Average interest rate | `AVG(interest_rate)` | 12.59% | `weighted_average_apr`: weighted by dollars funded | 11.59% |
| Delinquency rate | delinquent loans over all loans | 5.75% | `delinquency_rate`: 30+ days past due over active loans | 6.82% |
| Outstanding principal | `SUM(outstanding_principal)` after a join to payments | $404.9M | `outstanding_principal`: no join, active loans | $30.3M |

Each wrong answer is a valid query that runs without error.

## Design decisions

**Why raw schemas give wrong answers, and what the semantic layer fixes.** A schema says
`interest_rate double`. It does not say that the business averages it by dollars, that
"delinquent" means 30 or more days past due, that paid-off loans are not in the
denominator, or that `payments` has many rows per loan. The table above is what those
gaps cost. [semantic/](semantic/) has one file per subject area: tables and columns with
meaning and units, 17 metrics with their SQL expression, the filters that are part of the
definition, dimensions and synonyms, the join paths, and example question and SQL pairs.
The files are also the catalog. Terraform builds the Glue tables from them, the generator
writes Parquet from them and the guard resolves columns against them, so the model is
never told about a column that is not there. Loading validates the files against
themselves: every metric must be an aggregate over columns of its table, and a synonym
may not name two metrics.

**Why rules are enforced by rewriting SQL, outside the model.** The model's output is
treated as untrusted input, whether it comes from a careless model, a prompt injection
in a document it read, or an attacker with a valid login. A rule in a prompt holds until
it does not. The guard instead makes the rule a property of every statement that runs:
each table reference is replaced by a subquery with the caller's columns and row filter,
so there is no position in a statement from which the unfiltered table can be named.
Appending a `WHERE` would not do this: the first `UNION` or subquery reads around it.
[ADR 0001](docs/adr/0001-rewrite-every-table-reference.md) has the alternatives.

**Why Lake Formation is still there.** The guard is code that parses SQL, and a parser
can have a corner. Lake Formation does not look at the model's SQL at all: it filters
what the query's IAM role can read. `infra/modules/governance` generates one data cells
filter per group and table from the policy file (26 for the six groups and five tables
here) and grants it to that group's query role. The agent's own role has no access to the
lake and can only assume a query role. Two layers, written once, that fail in different
ways.

**Why read-only credentials are not enough.** They stop `DROP TABLE`. They do not stop a
West analyst's `SELECT` from reading South, a finance user's `SELECT *` from returning
social security numbers, or a `CROSS JOIN` from scanning the lake. Almost every statement
in the attack set is a read.

**`SELECT *` is allowed.** The star expands over a subquery that lists only the caller's
columns, so it cannot return a restricted one. Restricted columns are refused everywhere
else too, including in a `WHERE`, because a count filtered on a social security number
answers a question about it. [ADR 0002](docs/adr/0002-select-star-and-restricted-columns.md).

**A caller has exactly one data group.** A token with two data groups is refused, not
merged and not resolved by precedence. A union of two groups' rules cannot be expressed
as one row filter and one column list, and Lake Formation evaluates one role per query.
Someone who needs two regions gets a group that says so.
[ADR 0003](docs/adr/0003-one-data-group-per-caller.md).

**An allow-list, not a deny-list.** Every node of the parsed statement must be on a list
of known constructs and functions. Anything else is refused, including syntax the guard
has never seen. Functions are limited to ones that mean the same in Athena and in DuckDB,
which executes Athena queries on the local stack.
[ADR 0004](docs/adr/0004-fail-closed-allow-list-and-portable-sql.md).

**Bedrock Knowledge Bases or QuickSight Q instead of building this.** Both are managed
ways to ask data questions in natural language. A Bedrock knowledge base over a
structured store generates the SQL for you, and QuickSight's Q answers over datasets and
topics an author has prepared. They fit when the data already sits in a store they
support, when the access rules you need are ones the service applies itself, and when the
people asking are the service's own users. Building fits when the rules must hold for
arbitrary SQL from any client (this agent, another team's agent over MCP, a BI tool),
when one policy file has to drive both the application and Lake Formation, when you need
the model's statement and the executed statement side by side in an audit record, and
when a release has to pass a question and attack set you control. The semantic layer and
the evaluation set are worth having in either case.

**How cost is bounded.** Before a statement runs: a LIMIT of 200 is added when there is
none and a larger one is lowered to 1,000, joins must have a real condition, a statement
has at most five joins and eight table references, and row generators and table
functions are refused. While it runs: a 30-second deadline, after which the path calls
`StopQueryExecution`, and the workgroup's bytes-scanned cutoff, which clients cannot
override because the workgroup configuration is enforced. After it runs: at most 50 rows
of a result go back to the model, and query results expire from S3 after seven days.

**How the evaluation set is maintained, and why it is the release gate.** Questions and
gold statements are written by hand, by someone who knows what the business means. The
expected rows are not typed in and are not produced by the system under test:
`make eval-expected` cuts each caller's rows and columns out of the generator's rows in
Python, loads that slice into an in-process DuckDB and runs the gold statement on it
unmodified. A unit test fails if the stored answers and the generator disagree. A new
metric comes with a question. A new way around the guard, found in review or in an
incident, becomes an attack case before it is fixed. `make eval` exits non-zero on a
wrong answer, a failed attack case, any leaked row or identifier, a missing audit record
or a changed lake, and CI runs it on every push. The policy file and the semantic layer
ship inside the container image, so changing either is a release that has to pass it.

## Security model

| Threat | Control | Where |
| --- | --- | --- |
| Someone claims to be another user or group | RS256 JWT verified against the issuer's keys: signature, issuer, audience, expiry. Checked by AgentCore and again in the code | [identity.py](src/ask_the_lake/identity.py) |
| The model is talked into acting as someone else | The caller is bound into the tools when they are built. No tool takes an identity argument | [tools.py](src/ask_the_lake/tools.py) |
| A statement that is not a read | Exactly one statement, root must be a `SELECT` or a set operation of them | [guard.py](src/ask_the_lake/guard.py) |
| Stacked statements, comment tricks | Statement count after parsing. The executed SQL is generated from the tree without comments | guard.py |
| Another region's rows | Every table reference replaced by a row-filtered subquery. Lake Formation row filter on the group's query role | guard.py, [infra/modules/governance](infra/modules/governance/main.tf) |
| Borrower identifiers | Not in the subquery's column list. Every column must resolve. Lake Formation excluded columns | guard.py, infra/modules/governance |
| Tables outside the policy, `information_schema`, other catalogs | Scope-aware table resolution against the group's grant | guard.py |
| Reading files or URLs, engine metadata | Tables must be identifiers. Functions come from an allow-list | guard.py |
| Runaway cost | LIMIT, join rules, deadline, workgroup cutoff | guard.py, [athena.py](src/ask_the_lake/athena.py), [infra/modules/lake](infra/modules/lake/main.tf) |
| Direct access around the agent | Query roles have no S3 permission on the lake. The runtime role can only assume a query role | infra/modules/governance, [infra/modules/agent](infra/modules/agent/main.tf) |
| No trail, or a trail that can be edited | One record per statement, written before rows are returned. If the write fails, no rows. Object Lock on the audit bucket | [audit.py](src/ask_the_lake/audit.py), infra/modules/lake |
| A development target reaching a real account | Dummy keys, loopback endpoint, empty credential files, checked before every target and again in the tools | [scripts/preflight.sh](scripts/preflight.sh), [stack.py](src/lake_tools/stack.py) |

The refusal message goes back to the model as a tool result. The system prompt tells it
to fix a mistake and to stop when the reason is access. It does not need to obey: a
second attempt goes through the same path.

## Deploy to AWS

`infra/envs/aws` is the production environment. It composes four modules: `lake` (the
one the local stack applies), `governance` (Lake Formation registration, data cells
filters, grants and per-group query roles, generated from the policy file), `identity`
(the Cognito user pool, with one group per data group) and `agent` (ECR, the two
AgentCore runtimes, the gateway and its MCP target).

```bash
cd infra/envs/aws
cp terraform.tfvars.example terraform.tfvars    # account id, model id, Lake Formation admins

# 1. Create the ECR repository, then build and push the image. AgentCore Runtime runs arm64.
terraform init
terraform apply -target=module.agent.aws_ecr_repository.this
docker buildx build --platform linux/arm64 -t "$(terraform output -raw ecr_repository_url):<tag>" --push ../../..

# 2. Everything else, with image_tag set to the tag you pushed.
terraform apply

# 3. Load Parquet under s3://<lake_bucket>/lake/<table>/, with the columns in semantic/*.yaml.
# 4. Create staff users in the user pool and put each in exactly one data group.
```

Uncomment the S3 backend in `versions.tf` before a shared deployment. `make tf-validate`
validates this root and `make tf-test` plans it against a mocked provider with no
credentials: 116 resources, including the 26 data cells filters and their grants, and
asserts on what the policy file generated.

A new image is a new tag. Move the runtime's `live` endpoint to it after `make eval` has
passed for that commit.

## Tests and checks

| Command | What it covers |
| --- | --- |
| `make test` | 247 unit tests, no Docker. The guard: 55 statements that must be rejected with a named rule, 23 that must run, LIMIT handling, and the whole question and attack set executed on in-process DuckDB. A property test: for 300 random statements over five groups, the rewritten SQL on the full lake returns exactly what the raw statement returns on a database that only holds the caller's rows and columns. Also the semantic layer and policy loaders with 35 invalid-file cases, token verification including algorithm confusion, the Athena client, the audit path, the generator's determinism, and the agent loop with the scripted model |
| `make lint` | ruff, ruff format, mypy `--strict` on `src/` |
| `make tf-fmt tf-validate tf-test` | Terraform formatting, validation of both roots, a mocked plan of the AWS root |
| `make e2e` | 23 tests against the running stack: identity failures (401, 403), the statement Athena ran is the rewritten one, audit records in S3, the MCP path, the catalog after destructive statements, the workgroup configuration |
| `make eval` | The release gate described above |

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the first three in two
jobs and then starts the local stack and runs `make e2e` and `make eval`.

## Repository layout

```text
governance/policy.yaml     groups, row filters, restricted columns: the one governance file
semantic/                  one file per subject area: tables, columns, metrics, joins, examples
src/ask_the_lake/
  guard.py                 parse, allow-list, resolve tables, rewrite, resolve columns, limit
  query.py                 the governed query path: group, guard, Athena, audit
  governance.py            the policy file as per-caller access
  semantic.py              the semantic layer and its validation
  athena.py, audit.py      start, poll and page a query; write the audit record
  identity.py              JWT verification
  tools.py                 the five tools, bound to one caller
  agent.py, scripted.py    the Strands agent, the system prompt, the scripted model
  runtime.py               AgentCore Runtime entry point (/invocations, /ping)
  mcp_server.py            the same tools over MCP
src/lake_tools/            generator, seeding, development tokens, evaluation, demo
eval/                      questions.yaml, attacks.yaml, personas.yaml
results/                   eval.json and eval.md from the last `make eval`
infra/modules/             lake, governance, identity, agent
infra/envs/local           applied to the emulator by `make deploy`
infra/envs/aws             the production environment
tests/unit, tests/integration
docs/adr/                  four decision records
```

## License

MIT. See [LICENSE](LICENSE).
