TRACK2 := .venv/bin/track2
TASK   ?= d1.tra-cuu-doanh-so.s0001
AGENT  ?= vjpel.agent:VjpelAgent
N      ?= 2

.DEFAULT_GOAL := help
.PHONY: help setup check doctor tasks oracle terminus run examples batch resume pack need-id

help: ## Show this help
	@awk -F ':.*## ' '/^[a-z-]+:.*## / {printf "  make %-10s %s\n", $$1, $$2}' $(firstword $(MAKEFILE_LIST))
	@echo
	@echo "  TASK=$(TASK)  AGENT=$(AGENT)  N=$(N)  ID=<batch id>"

setup: ## Install track2 into .venv
	uv sync --locked

check: ## Check the harness offline with a fake model (no tokens)
	.venv/bin/python -m vjpel.selfcheck

doctor: ## Check Docker, images, gateway and models
	$(TRACK2) doctor

tasks: ## List example tasks
	@ls tasks/examples

oracle: ## Run the sample solution on TASK (no tokens)
	$(TRACK2) run -p tasks/examples/$(TASK) -a oracle

terminus: ## Run the built-in terminus-2 agent on TASK (uses tokens)
	$(TRACK2) run -p tasks/examples/$(TASK) -a terminus-2

run: ## Run AGENT on TASK (uses tokens)
	$(TRACK2) run -p tasks/examples/$(TASK) --agent-import-path $(AGENT)

examples: ## Run AGENT on all example tasks (uses tokens)
	$(TRACK2) run -p tasks/examples --agent-import-path $(AGENT) -n $(N)

batch: need-id ## Official run on all public tasks, needs ID (uses many tokens)
	$(TRACK2) batch run --batch-id $(ID) --agent-import-path $(AGENT) -n $(N)

resume: need-id ## Resume an interrupted batch, needs ID
	$(TRACK2) batch resume $(ID)

pack: need-id ## Create batch_<ID>.zip for submission, needs ID
	$(TRACK2) submit pack $(ID)

need-id:
	@test -n "$(ID)" || { echo "Missing ID, example: make batch ID=b0001"; exit 1; }
