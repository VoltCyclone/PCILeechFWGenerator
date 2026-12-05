# Contributing

Thanks for helping improve PCILeech Firmware Generator. This guide covers reporting issues, setting up a development environment, and submitting changes. Participation is governed by the [Code of Conduct](CODE_OF_CONDUCT.md).

## Reporting issues

Use the [issue templates](https://github.com/VoltCyclone/PCILeechFWGenerator/issues/new/choose).

- **Bugs:** include the exact command, the full error output, expected versus actual behavior, and your hardware. From a source checkout, run `help_ticket.sh` and attach its output after removing anything you don't want public (it includes your hostname and `lspci` list).
- **Feature requests:** describe the use case and the change you'd like.
- **Questions:** ask on [Discord](https://discord.gg/dwQfMNsb7W).
- **Security issues:** follow [SECURITY.md](SECURITY.md). Never open a public issue.

Don't post device serials, UUIDs or donor dumps in public reports.

## Development setup

You can edit and test on any OS, but collecting from a donor and running the full pipeline needs Linux with VFIO.

```bash
git clone --recurse-submodules https://github.com/voltcyclone/PCILeechFWGenerator.git
cd PCILeechFWGenerator
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pre-commit install
pre-commit install --hook-type commit-msg
```

Board definitions live in the `lib/voltcyclone-fpga` submodule. If you cloned without `--recurse-submodules`, run `git submodule update --init --recursive`. Changes to board files belong in [voltcyclone-fpga](https://github.com/VoltCyclone/voltcyclone-fpga); this repo then bumps the submodule pointer.

To build the Stage 2 container image (the checkout must be a git clone, not a ZIP):

```bash
make container
```

## Tests and checks

```bash
make test          # full suite with coverage
make test-unit     # unit tests only
make test-fast     # skip slow tests
python -m pytest tests/test_foo.py -x   # one file
python -m pytest -n auto                # parallel

make lint          # flake8 + mypy
make format        # black + isort
make security      # bandit + dependency audit
make sv-lint       # SystemVerilog declaration-order lint
make check-templates-strict   # every Jinja2 variable must be defined
```

Tests marked `hardware` are skipped in CI. Run `make help` for every target.

## Code rules

- Black and isort (line length 88), flake8 and mypy clean. Type hints and Google-style docstrings on public functions.
- Log with `logger = get_logger(__name__)` from `src/log_config`, and use the `log_*_safe` helpers from `src/string_utils` for any line that includes donor data.
- Never use `shell=True` in subprocess calls.
- Never add placeholder donor IDs (`0xDEAD`, `0xBEEF`, `0x1234`, `0xFFFF`, or real IDs used as defaults) to templates or rendering code. Donor identity and timing values must come from the collected profile, so don't add fallbacks for them in `configs/fallbacks.yaml`.
- In SystemVerilog templates, end every `case` with `default:` and declare `genvar` outside generate blocks.
- When adding a template, declare its variables in `src/templating/template_context_validator.py`, and prefer explicit defaults over `is defined` checks.
- Use Pydantic models for structured donor data. Check `src/device_clone/` for an existing model first.

## Submitting changes

1. Branch from `main`.
2. Add tests for new behavior and run the suite.
3. Use conventional commit messages (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`). `git-cliff` builds `CHANGELOG.md` from them, so don't edit the changelog by hand.
4. Open a pull request using the template. Flag changes that touch firmware generation, VFIO or the build pipeline in its risk section.

CI runs tests, lint and security scans, and a maintainer approval is required to merge.

## Releases

Versions come from git tags through `setuptools-scm`; there is no version file to edit. Maintainers release with:

```bash
make release VERSION=X.Y.Z
```

This regenerates the changelog, tags `vX.Y.Z` and pushes. The release workflow then publishes to PyPI (tags containing `alpha`, `beta` or `rc` go to TestPyPI).
