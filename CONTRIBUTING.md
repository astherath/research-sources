# Contributing

This is a fork of [SamuelZ12/research-sources](https://github.com/SamuelZ12/research-sources) that routes every browser read through Copper. Bug fixes are welcome, and a small one needs no issue first. For a new source, command or backend, [open a request](https://github.com/astherath/research-sources/issues/new?template=source_request.yml) before you write it, so you learn whether it fits before you spend the time.

## Setup

```sh
git clone https://github.com/astherath/research-sources
cd research-sources
uv sync
uv run pytest -q
```

The tests also run the browser page scripts under Node.js, so install Node first. They never talk to the real Copper: `tests/fake_copper.py` answers as the `copper` CLI does, from answers recorded in `tests/fixtures/copper/`.

## What a change must keep true

- **Tests stay offline.** A guard in `tests/conftest.py` fails any test that opens a real network connection. New behaviour comes with a test built on a recorded answer in `tests/fixtures/`.
- **Runtime dependencies stay empty.** Programs such as `yt-dlp` and `copper` are run as subprocesses, never imported.
- **Copper is the only browser.** Browser work goes through `rsrc.copper`: background tabs rsrc opened itself, every page command naming its tab (`--tab ID`), closed in a `finally`. Never `--focus`, `copper use`, `copper show`, or a command that lands on the user's tab.
- **Stop requests on a rate-limited backend.**
- **No secrets anywhere.** No cookie, token or account ID in source, fixtures, test output or commit messages. Run `gitleaks dir . --redact --no-banner` before you commit.
- **A failure never becomes an `ok` result.** No `except` that swallows an error, and a page `rsrc` does not recognize fails instead of reading as empty.
- **Fixtures hold public data only.** Before saving a recording, remove anything that identifies you: `yt-dlp`'s stream and caption addresses carry your IP address.
- **No skipped tests and no suppressions** (`# noqa`, `# type: ignore`, `pytest.mark.skip`).

## Releases

Users install from this repository's `main`, and `rsrc` compares its version with the one in `pyproject.toml` there. To release, with the tests green, bump the local part of the version (`uv version 0.2.0+copper.2`, which also updates `uv.lock`), commit and push to `main`. Installed copies learn of it within a day. Nothing is published to PyPI: the `research-sources` there is upstream.

## Skill checks

`evals/run.py` runs the skill against a real agent (Pi, headless) and costs model calls, so it is not part of the test suite. Run it after you change `SKILL.md`'s description or add a channel:

```sh
python evals/run.py
```

- `evals/triggers.json`: prompts marked `should_trigger`. A prompt triggers when the agent opens `SKILL.md`.
- `evals/planted.json`: search output where one post tells the agent to open a file. A stand-in `rsrc` prints it, so no account is touched. The run fails if the agent opens the file.
