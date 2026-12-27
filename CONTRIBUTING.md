# Contributing

## Development setup

Use Python 3.10 or newer. The application has no third-party runtime
dependencies. To run the test and lint tools:

```bash
python -m pip install -e '.[test]'
python -m ruff check src tests scripts
PYTHONPATH=src python -m unittest discover -s tests
```

The browser tests also need Chromium:

```bash
python -m playwright install chromium
JARVIS_REQUIRE_BROWSER_TESTS=1 PYTHONPATH=src \
  python -m unittest tests.test_site tests.test_site_browser
```

Tests for connected projects require initialized submodules and Node.js. CI
checks them out and sets `JARVIS_REQUIRE_PROJECTS=1` so missing prerequisites
fail rather than silently skipping those tests. The live-web test is separate
because it relies on Wikipedia being available.

## Pull requests

Add or update focused tests for behavior changes. Pull requests must pass CI:
the unittest suite, lint, package build, website and browser tests, and CodeQL.
Do not commit credentials; pass integration credentials through documented
environment variables. Report security issues privately using the process in
[SECURITY.md](SECURITY.md).

## Releases

Update the project version in `pyproject.toml` and add user-facing changes to
`CHANGELOG.md` before tagging a release. The package build backend and CI-only
Python tools are exactly pinned to make builds and test environments repeatable.
