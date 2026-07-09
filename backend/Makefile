# Odin v2 backend — common tasks.  Usage: make <target>
.PHONY: help venv install dev run test clean

help:
	@echo "make venv     - create .venv"
	@echo "make install  - install runtime deps into .venv"
	@echo "make dev      - install runtime + test deps"
	@echo "make run      - start the server (port 1201, or $$ODIN_PORT)"
	@echo "make test     - run the pytest suite"

venv:
	python3 -m venv .venv

install: venv
	. .venv/bin/activate && pip install -r requirements.txt

dev: venv
	. .venv/bin/activate && pip install -r requirements-dev.txt

run:
	./run.sh

test:
	python -m pytest -q

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} + ; \
	rm -rf .pytest_cache
