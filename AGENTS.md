# Repository instructions

This repository contains the LLM Wiki framework and synthetic examples only.
Do not commit private wikis, source documents, usage logs, endpoint settings or credentials.

Keep semantic judgment in the skill and deterministic operations in Python.
Keep hooks local, transparent and non-destructive. Do not overwrite initialized wikis.

Use GitHub Issues for public work. Keep security reports and private evidence out
of public issues. Update documentation and tests when a plugin contract changes.

Run the tests from the repository root:

```sh
uv sync --frozen --project plugins/llm-wiki
uv run --frozen --project plugins/llm-wiki python -m unittest discover -s tests
git diff --check
```
