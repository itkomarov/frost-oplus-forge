# ==============================================================================
# FROST OXYGEN/REALME FORGE — Convenience Makefile for VDS & Local Dev
# ==============================================================================
SHELL := /usr/bin/env bash
PROFILE ?= realmeui3_max
DONOR ?=
STOCK ?=
JOBS ?= $(shell command -v nproc >/dev/null 2>&1 && nproc || echo 4)
PORT ?= 8080

.PHONY: help setup tui verify kernel prebuilt-kernel hal port tuning custom repack package all all-fast docker-image docker-build docker-tui serve clean

help:
	@./forge.sh --help

setup:
	@./forge.sh setup-vds

tui:
	@python3 tools/frost_tui.py

verify:
	@python3 tests/run_all_checks.py

kernel:
	@./forge.sh kernel --jobs "$(JOBS)"

prebuilt-kernel:
	@./forge.sh prebuilt-kernel

hal:
	@./forge.sh hal-pack

all:
	@./forge.sh all --profile "$(PROFILE)" --jobs "$(JOBS)" \
		$(if $(DONOR),--donor "$(DONOR)",) \
		$(if $(STOCK),--stock "$(STOCK)",)

all-fast:
	@./forge.sh all --skip-kernel --profile "$(PROFILE)" --jobs "$(JOBS)" \
		$(if $(DONOR),--donor "$(DONOR)",) \
		$(if $(STOCK),--stock "$(STOCK)",)

docker-image:
	docker compose -f docker-compose.vds.yml build

docker-build: docker-image
	docker compose -f docker-compose.vds.yml run --rm frost-forge all \
		--profile "$(PROFILE)" --jobs "$(JOBS)" \
		$(if $(DONOR),--donor "$(DONOR)",) \
		$(if $(STOCK),--stock "$(STOCK)",)

docker-tui: docker-image
	docker compose -f docker-compose.vds.yml run --rm --entrypoint python3 frost-forge tools/frost_tui.py

serve:
	@echo "Serving dist/ on http://0.0.0.0:$(PORT)/ ..."
	@python3 -m http.server "$(PORT)" --directory dist

clean:
	rm -rf work out
