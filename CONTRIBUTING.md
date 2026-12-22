# Contributing to Kinmem

Start with an issue describing the behavior, the expected result and the smallest
fictional conversation that illustrates the difference. Keep all project material
in English. Use synthetic data and mocked model calls. Never attach a real profile,
chat, gateway response, API key or production log.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test,providers]' build
python -m pytest
python examples/quickstart.py
python examples/sqlite_chat.py
python -m build
```

Without the `providers` extra the adapter tests in `tests/test_providers.py` are
skipped; CI runs the suite both without and with it. Keep the runtime independent
of model SDKs. Include tests for failure paths and cross-user isolation when
relevant. For prompt changes, describe the evaluations
you ran and their limits. An offline fixture can check plumbing, but cannot
establish model quality. Document changes to stored data and upgrade implications.
Use focused commits and explain any public API change in the pull request.

Be considerate and specific in reviews. Discuss the code and leave room for
different levels of experience. For security concerns use [private reporting](SECURITY.md).
