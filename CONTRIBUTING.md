# Contributing

Issues and pull requests are welcome at https://github.com/Dylan-Watts4/datadiff.

## Setup

Python 3.12. From a checkout:

```bash
uv python install 3.12
uv sync --locked
make lint
make test
```

`make lint` is ruff, the ruff formatter, and `mypy --strict` on `datadiff/`. `make test` is pytest, including the golden reports and the Hypothesis properties.

## Notes for a change

- The supported public API is `datadiff.api`. Record a behaviour or API change in `CHANGELOG.md`.
- Error codes are the `DDnnn` values in `datadiff/errors.py`. Do not renumber a code that has already shipped. Document any new code in the README.
- Fixtures are synthetic. `fixtures/gen.py` builds them from fixed seeds. Do not add real customer or personal data.
- The runtime does not use the network and does not send telemetry.
- `make golden-update` rewrites `tests/goldens`. Run it only together with a `REPORT_FORMAT_VERSION` bump.
- `make licences` checks dependency licences and rewrites `THIRD_PARTY_NOTICES`.

Security reports go through the private GitHub advisory form in `SECURITY.md`, not through a public issue.
