# Everything here runs against a local emulator with dummy credentials.
# No target can reach real AWS: see scripts/preflight.sh and infra/envs/local/provider.tf.

SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

-include .env

EMULATOR_PORT ?= 45680
AGENT_PORT    ?= 45681
MCP_PORT      ?= 45682
LAKE_SEED     ?= 20261128
MODEL         ?= scripted

# --- the sandbox ------------------------------------------------------------------
# Dummy credentials, an explicit loopback endpoint, empty credential files, and no
# profile. Exported to every recipe; preflight.sh re-checks them before each use.
SANDBOX := $(CURDIR)/.run/sandbox
unexport AWS_PROFILE AWS_DEFAULT_PROFILE AWS_SESSION_TOKEN AWS_ROLE_ARN AWS_WEB_IDENTITY_TOKEN_FILE AWS_SECURITY_TOKEN
export AWS_ACCESS_KEY_ID           := test
export AWS_SECRET_ACCESS_KEY       := test
export AWS_REGION                  := us-east-1
export AWS_DEFAULT_REGION          := us-east-1
export AWS_SHARED_CREDENTIALS_FILE := $(SANDBOX)/credentials
export AWS_CONFIG_FILE             := $(SANDBOX)/config
export AWS_EC2_METADATA_DISABLED   := true
export LAKE_ENDPOINT_URL           := http://localhost:$(EMULATOR_PORT)
export AWS_ENDPOINT_URL            := $(LAKE_ENDPOINT_URL)
export LAKE_AGENT_URL              := http://localhost:$(AGENT_PORT)
export LAKE_MCP_URL                := http://localhost:$(MCP_PORT)/mcp
export EMULATOR_PORT AGENT_PORT MCP_PORT LAKE_SEED
# Progress lines appear as they happen, also when output is piped (CI logs).
export PYTHONUNBUFFERED            := 1

COMPOSE   := docker compose
TERRAFORM := $(COMPOSE) run --rm -T terraform
PY        := uv run python
TOOL      := $(PY) -m lake_tools

.PHONY: help
help: ## List targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

.PHONY: setup sandbox preflight
setup: ## Install the Python environment from uv.lock
	uv sync --frozen

sandbox:
	@mkdir -p $(SANDBOX) && : > $(SANDBOX)/credentials && : > $(SANDBOX)/config

preflight: sandbox ## Check that nothing can reach real AWS
	@./scripts/preflight.sh

# --- local stack ------------------------------------------------------------------

.PHONY: up down logs
up: preflight ## Start the emulator and wait until it is healthy
	$(COMPOSE) up -d --wait floci
	@curl -fsS $(LAKE_ENDPOINT_URL)/_floci/health | $(PY) -c "import json,sys; d=json.load(sys.stdin); print('emulator: floci', d['version'], d['edition'])"

down: ## Stop the stack and delete all of its state
	$(COMPOSE) --profile tools --profile app down -v --remove-orphans
	@rm -rf infra/envs/local/terraform.tfstate infra/envs/local/terraform.tfstate.backup .run

logs: ## Tail the emulator, agent and MCP server logs
	$(COMPOSE) --profile app logs -f floci duck agent mcp

# --- deploy -----------------------------------------------------------------------

.PHONY: deploy infra outputs seed issuer app destroy
deploy: infra seed issuer app ## terraform apply to the emulator, load the lake, start the agent and the MCP server

infra: preflight ## terraform apply against the emulator
	$(TERRAFORM) init -input=false
	$(TERRAFORM) apply -input=false -auto-approve
	@$(MAKE) --no-print-directory outputs

outputs: preflight
	@mkdir -p .run
	@$(TERRAFORM) output -json > .run/outputs.json

seed: preflight ## Generate the Parquet files from the seed and upload them
	$(TOOL).seed --seed $(LAKE_SEED)

issuer: ## Create the development token issuer's key pair and the containers' environment file
	$(TOOL).devtokens init

app: preflight ## Build and start the agent and the MCP server
	LAKE_MODEL=$(MODEL) $(COMPOSE) --profile app up -d --build --wait agent mcp

destroy: preflight ## terraform destroy against the emulator
	$(TERRAFORM) destroy -input=false -auto-approve

# --- the proof --------------------------------------------------------------------

.PHONY: e2e demo eval eval-expected
e2e: preflight ## End-to-end tests against the running local stack
	uv run pytest tests/integration -m integration -v

demo: preflight ## Ask the same questions as different people and print what each gets back
	$(TOOL).demo

eval: preflight ## Run the question set and the attack set through the agent; writes results/eval.json and results/eval.md
	$(TOOL).evaluate --model $(MODEL)

eval-expected: ## Recompute the expected answers in eval/*.yaml from the generator's rows (no stack needed)
	$(TOOL).expected --seed $(LAKE_SEED) --write

# --- quality ----------------------------------------------------------------------

.PHONY: test lint typecheck fmt tf-fmt tf-validate tf-test check
test: ## Unit tests (no Docker)
	uv run pytest

lint: ## ruff (lint and format check) and mypy
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

typecheck: ## mypy only (also part of lint)
	uv run mypy

fmt: ## Format Python and Terraform
	uv run ruff format .
	uv run ruff check --fix .
	$(COMPOSE) run --rm -T -w /workspace/infra terraform fmt -recursive

tf-fmt: ## terraform fmt -check
	$(COMPOSE) run --rm -T -w /workspace/infra terraform fmt -check -recursive -diff

tf-validate: ## terraform validate on both roots (no credentials, no backend)
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/local terraform init -backend=false -input=false >/dev/null
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/local terraform validate
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/aws terraform init -backend=false -input=false >/dev/null
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/aws terraform validate

tf-test: ## Plan the AWS root against a mocked provider and check what the policy file generates
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/aws terraform init -backend=false -input=false >/dev/null
	$(COMPOSE) run --rm -T -w /workspace/infra/envs/aws terraform test

check: lint test tf-fmt tf-validate tf-test ## Everything that does not need the running stack
