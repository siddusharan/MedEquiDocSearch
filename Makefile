# MedEquiDocSearch shortcuts. Run `make setup` once, then `make run`.
PY := .venv/bin/python

.PHONY: setup run test clean

setup:  ## create .venv, install dependencies and the headless browser
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements.txt
	.venv/bin/scrapling install

run:    ## start the server on http://127.0.0.1:8765
	$(PY) docsearch/server.py

test:   ## run the offline test suite
	$(PY) -m pytest -q

clean:  ## remove caches
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf .pytest_cache
