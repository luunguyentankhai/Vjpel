TRACK2 := .venv/bin/track2
TASK   ?= d1.tra-cuu-doanh-so.s0001
AGENT  ?= vjpel.agent:VjpelAgent
N      ?= 2
DOCKER ?= docker
IMAGE  ?= vjpel:v1
REPORT := docs/bao_cao_ky_thuat.pdf

# Same limits as the round 2 grader
SANDBOX := --rm -i --network none --read-only --user 65534:65534 \
	--tmpfs /tmp:size=1g --tmpfs /work:size=1g -e HOME=/work \
	--cap-drop ALL --security-opt no-new-privileges --memory 4g --cpus 2 \
	-e LITELLM_LOCAL_MODEL_COST_MAP=True --entrypoint python

.DEFAULT_GOAL := help
.PHONY: help setup check check-docs doctor tasks oracle terminus run examples batch resume pack submission need-id

help: ## Show this help
	@awk -F ':.*## ' '/^[a-z-]+:.*## / {printf "  make %-10s %s\n", $$1, $$2}' $(firstword $(MAKEFILE_LIST))
	@echo
	@echo "  TASK=$(TASK)  AGENT=$(AGENT)  N=$(N)  ID=<batch id>"

setup: ## Install track2 into .venv
	uv sync --locked

check: ## Check the harness offline with a fake model (no tokens)
	.venv/bin/python -m vjpel.selfcheck

check-docs: ## Read every task document in the offline base image (needs Docker, no tokens)
	.venv/bin/python -m scripts.check_documents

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

submission: ## Round 2: build, check and export dist/code.zip and dist/image.tar.gz
	@test -f $(REPORT) || { echo "Missing $(REPORT)"; exit 1; }
	mkdir -p dist
	rm -f dist/code.zip dist/image.tar dist/image.tar.gz
	$(DOCKER) build --platform linux/amd64 --provenance=false -t $(IMAGE) .
	zip -q -r dist/code.zip vjpel submission.json Dockerfile .dockerignore pyproject.toml README.md \
		-x '*/__pycache__/*' '*/.env*'
	zip -q -j dist/code.zip $(REPORT)  # -j: the report must sit at the zip root
	$(DOCKER) run $(SANDBOX) -v "$(CURDIR)/dist/code.zip:/code.zip:ro" $(IMAGE) - /code.zip < scripts/verify_submission.py
	$(DOCKER) run $(SANDBOX) $(IMAGE) -m vjpel.selfcheck
	$(DOCKER) save $(IMAGE) > dist/image.tar
	gzip dist/image.tar
	@ls -lh dist/code.zip dist/image.tar.gz
	cd dist && sha256sum image.tar.gz code.zip

need-id:
	@test -n "$(ID)" || { echo "Missing ID, example: make batch ID=b0001"; exit 1; }
