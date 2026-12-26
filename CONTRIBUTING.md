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
python examples/recover_memory.py
python -m build
```

The [code map](docs/REFERENCE.md#code-map) says which module owns which stage. Keep
[`docs/REFERENCE.md`](docs/REFERENCE.md) in step with any change to a public name, a protocol,
an event or a model call.

Without the `providers` extra the adapter tests in `tests/test_providers.py` are
skipped; CI runs the suite both without and with it. Keep the runtime independent
of model SDKs. Include tests for failure paths and cross-user isolation when
relevant. For prompt changes, describe the evaluations
you ran and their limits. An offline fixture can check plumbing, but cannot
establish model quality. Document changes to stored data and upgrade implications.
Use focused commits and explain any public API change in the pull request.

The benchmark lives in [`benchmark/`](benchmark/README.md) and is not part of the package:
its dependencies are its own and the wheel does not contain it. Run its offline smoke and
`python -m pytest benchmark/tests` after changing the harness, the dataset or anything the
measurement depends on, and read [`benchmark/METHOD.md`](benchmark/METHOD.md) before quoting
a number from it.

Be considerate and specific in reviews. Discuss the code and leave room for
different levels of experience. For security concerns use [private reporting](SECURITY.md).
