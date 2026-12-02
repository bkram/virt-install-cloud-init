PYTHON ?= /usr/bin/python3
RUFF ?= ruff
BASEDPYRIGHT ?= pipx run basedpyright

.PHONY: check lint typecheck test coverage integration integration-clean \
	format clean install uninstall

## check: lint, type-check, then run the tests with coverage
check: lint typecheck coverage

lint:
	$(RUFF) check
	$(RUFF) format --check

# --pythonpath lets the checker find python3-libvirt in the system interpreter.
typecheck:
	$(BASEDPYRIGHT) --pythonpath $(PYTHON)

test:
	$(PYTHON) -m pytest

## coverage: run the tests under coverage.py (python3-coverage); see .coveragerc
coverage:
	$(PYTHON) -m coverage run -m pytest
	$(PYTHON) -m coverage report

## integration: build, log in to, check and remove a real VM (about a minute)
integration:
	CLOUDVM_INTEGRATION=1 $(PYTHON) -m pytest -m integration -s -v

## integration-clean: remove cloudvm-it-* VMs and volumes left by an aborted run
integration-clean:
	$(PYTHON) -m tests.integration.cleanup

## format: apply the formatter and safe lint fixes
format:
	$(RUFF) format
	$(RUFF) check --fix

clean:
	rm -rf build *.egg-info .coverage

## install: install the commands for this user with pipx
# The system interpreter and its site-packages provide python3-libvirt and
# python3-gi, which are not on PyPI. clean first: setuptools reuses build/,
# so a deleted module could otherwise end up in the installed copy.
install: clean
	pipx install --force --python $(PYTHON) --system-site-packages .

uninstall:
	pipx uninstall virt-install-cloud-init
