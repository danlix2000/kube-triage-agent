.DEFAULT_GOAL := help

.PHONY: help install hooks lint format test check-style

help: ## List every target with a short description
	@sh scripts/make_help.sh Makefile

install: ## Create the virtual environment and install all dependencies from uv.lock
	uv sync --locked

hooks: ## Install the pre-commit git hooks
	uv run --locked pre-commit install

lint: ## Run the ruff linter, the ruff format check, and mypy
	uv run --locked ruff check .
	uv run --locked ruff format --check .
	uv run --locked mypy

format: ## Format the code and apply safe lint fixes with ruff
	uv run --locked ruff format .
	uv run --locked ruff check --fix .

test: ## Run the test suite with pytest
	uv run --locked pytest

check-style: ## Check text files for forbidden dashes and semicolons
	uv run --locked python scripts/check_style.py
