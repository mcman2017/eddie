UV ?= uv
PY := $(UV) run python

.PHONY: setup test lint fmt hygiene sample fetch index stats cone landscape mainline crosswalk figures plan seed dev api web web-build docker compose-up compose-down k8s-validate sandbox-image rehearse narration favicon sync-demo-video

setup: ## install Python deps into .venv and web deps into web/node_modules
	$(UV) sync
	npm --prefix web install

test: ## full offline test suite ($0, no network)
	$(UV) run pytest

lint:
	$(UV) run ruff check .

fmt:
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

hygiene: ## fail if any tracked file is licensed data, local state or a secret
	python3 scripts/check_repo_hygiene.py

sample: ## synthetic mini Lean tree for instant local testing
	$(PY) scripts/fetch_riemann_archive.py --sample

fetch: ## resumable, checksum-verified download of the 14-part archive + p0 stats + remark.pdf
	$(PY) scripts/fetch_riemann_archive.py --p0 --pdf

index: ## build the $0 structural index from the extracted archive
	$(PY) -m eddie.cli index build --src data/raw/extracted

stats:
	$(PY) -m eddie.cli index stats

cone: ## $0 declaration graph, live proof cone, pillars and zoom tree (needs the index)
	$(PY) -m eddie.cli cone build

landscape: ## $0 zeta terrain + proof wave + findings for the 3D critical strip (needs the cone)
	$(PY) -m eddie.cli build-landscape

mainline: ## $0 the main line: exact reference paths from the theta chain to the Riemann hypothesis (needs the cone)
	$(PY) -m eddie.cli build-mainline

crosswalk: ## $0 the remark's 20 milestones, each checked against live Lean declarations by chapter (needs the cone)
	$(PY) -m eddie.cli build-crosswalk

figures: ## $0 data for the summary's figures: ζ in polar form, the √x ceiling, the chain length (mpmath, numpy)
	$(PY) -m eddie.cli build-figures

plan: ## exact tiered Ember work plan inside $$6.50 ($0: no model calls)
	$(PY) -m eddie.cli plan-budget --target-usd 6.50

seed: ## $0 sandbox witnesses for the explorer, labeled seed (never Ember output)
	$(PY) -m eddie.cli seed-demo

sandbox-image: ## the container that model-written witness scripts run in (no network, job dir only)
	docker build --target sandbox -t eddie-sandbox:local .

rehearse: ## $0 end-to-end calibrate on the mock backend, into data/state/rehearsal.sqlite
	EDDIE_BACKEND=mock $(PY) -m eddie.cli run-ember --phase calibrate
	$(PY) -m eddie.cli run-ember status --db data/state/rehearsal.sqlite

VOICE ?= am_michael
narration: ## render the visual tour's voice-over to web/public/audio/tour/ (Kokoro, local CPU, $0)
	$(UV) run --group voice python scripts/build_tour_narration.py --voice $(VOICE) --audition

favicon: ## the E-for-Ember icon (favicon.svg, favicon.ico, apple-touch-icon.png) in web/public/ (Pillow, $0)
	$(PY) scripts/build_favicon.py

sync-demo-video: ## copy the latest film from ~/eddie-demo/out into data/media/ (read-only there)
	scripts/sync_demo_video.sh

dev: ## API on 127.0.0.1:8765 + Vite on 127.0.0.1:5173; Ctrl-C stops both
	@trap 'kill 0' INT TERM EXIT; \
	$(UV) run uvicorn eddie.api.app:app --host 127.0.0.1 --port 8765 & \
	npm --prefix web run dev & \
	wait

api: ## read-only API on 127.0.0.1:8765
	$(UV) run uvicorn eddie.api.app:app --host 127.0.0.1 --port 8765

web: ## Vite dev server on :5173 (proxies /api to :8765)
	npm --prefix web run dev

web-build:
	npm --prefix web run build

docker:
	docker build -t eddie:dev .

compose-up: ## keyless read-only API container on 127.0.0.1:8765
	install -d -m 700 "$${HOME}/.local/share/eddie" "$${HOME}/.local/share/eddie/public"
	mkdir -p data/index
	docker compose up -d --build

compose-down:
	docker compose down

k8s-validate: ## render + client-side validate only; never applies
	kubectl kustomize k8s/base | kubectl apply --dry-run=client -f -
	kubectl kustomize k8s/overlays/prod.example | kubectl apply --dry-run=client -f -
