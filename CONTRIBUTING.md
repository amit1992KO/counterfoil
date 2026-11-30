# Contributing

Counterfoil is a one-person project. Issues and small, focused pull requests are welcome;
please open an issue before starting anything large.

## Set up

Python 3.11 or newer on macOS. Linux is not yet verified.

```sh
git clone https://github.com/cheeky-amit/counterfoil.git
cd counterfoil
python3 -m pip install 'textual>=8,<9' pytest ruff
```

## Check your change

```sh
ruff format --check .
ruff check .
python3 -m unittest discover -s tests
python3 -m pytest session_tests -q
```

The session suite takes about 15 minutes. While iterating, run the one file that covers your
change, for example `python3 -m pytest session_tests/test_native_sessions.py -q`, and run the
full suite before opening a pull request. CI runs all four commands on Python 3.11 and 3.14.

## Conventions

- Commit messages follow Conventional Commits: `feat|fix|refactor|docs|test|chore|perf|ci: description`.
- Work on a branch and open a pull request; `main` only moves through merges.
- Code and docs change together. A new module gets a line in the architecture list in
  [AGENTS.md](AGENTS.md).
- Tests use synthetic projects only. Do not commit real session logs, provider transcripts or
  anything under `outputs/`.
- `sources/` is reference material and stays byte for byte as it is.
- Counterfoil reports what it supplied to a model, never what the model did with it. Keep that
  boundary in user-facing text: see "What Counterfoil refuses to say" in the [README](README.md).

## Security

Counterfoil launches provider CLIs and reads local session logs. If you find a way to make it
open, follow or write a path it should refuse, please report it privately through GitHub's
"Report a vulnerability" button on the Security tab rather than a public issue.
