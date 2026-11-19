.PHONY: install lint test check

install:
	python -m pip install -e ".[dev]"

lint:
	python -m ruff check .
	python -m ruff format --check .

test:
	python -m pytest

check:
	python scripts/check.py
