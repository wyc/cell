.DEFAULT_GOAL := build
.PHONY: build verify scan check-updates test-workbench build-tools verify-tools smoke-tools smoke

build-tools:
	./scripts/build-purple --offline

verify-tools: verify

smoke-tools: smoke

smoke:
	./scripts/build-purple --smoke

build:
	./scripts/build-purple

verify:
	./scripts/build-purple --verify

scan:
	./scripts/build-purple --scan

check-updates:
	./scripts/check-purple-updates

test-workbench:
	python3 -B -m unittest discover -s tests -p 'test_purple*.py'
	./scripts/build-purple --plan >/dev/null
	bash -n scripts/build-purple
	bash -n images/base/test-lima
	bash -n images/purple/guest-smoke

.PHONY: test-folio build-folio verify-folio smoke-folio
test-folio:
	python3 -B -m unittest discover -s tests -p 'test_folio*.py'
	./scripts/build-folio --plan >/dev/null
	bash -n scripts/build-folio
	bash -n images/base/test-lima
	bash -n images/folio/guest-smoke

build-folio:
	./scripts/build-folio

verify-folio:
	./scripts/build-folio --verify

smoke-folio:
	./scripts/build-folio --smoke
