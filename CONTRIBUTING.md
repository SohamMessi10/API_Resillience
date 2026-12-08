# Contributing

## Setup

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pip install pre-commit==4.7.0 && pre-commit install   # optional
```

## Checks

CI runs these on Python 3.11 and 3.12; run them before you push:

```bash
ruff check .
ruff format --check .
mypy
pytest -q
```

The test suite runs in about two seconds. Keep it that way:

- **No real sleeps.** Anything that waits goes through a `Clock`; tests use
  `FakeClock`, which advances instantly and records every sleep. Assert the
  exact delays rather than timing them.
- **No network.** Unit tests script responses with `httpx.MockTransport`
  (see `make_client` in `tests/conftest.py`). Integration tests run the mock
  server in-process through `httpx.ASGITransport`, sharing one `FakeClock`
  with the client.
- **Regression tests first.** A bug fix comes with a test that fails without
  the fix.
- Property tests (Hypothesis) live in `tests/test_properties_*.py`. If one
  finds a counterexample, check it by hand before deciding whether the code
  or the property is wrong.

## Experiment results

`experiments/results/` holds the output of real runs. Never edit those files
by hand. To change a published number, change the code, re-run the command
recorded at the top of `results.md`, and update the README from the new output.
If the code under test changed, re-run every published experiment so all
numbers come from one version.

## Commits and pull requests

- One logical change per commit, and every commit keeps ruff, mypy and pytest
  passing.
- Commit messages use a type prefix: `feat:`, `fix:`, `docs:`, `test:`,
  `refactor:`, `ci:`, `chore:`.
- Add user-visible changes to `CHANGELOG.md` under "Unreleased".
- Claims in docs must be things you ran or measured. Mark anything else as
  not yet verified.
