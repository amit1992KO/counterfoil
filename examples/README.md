# Runnable examples

These examples create temporary synthetic projects and do not read or modify an
existing checkout. They do not start a model, call a connector or prove model
compliance.

## Project-owned entry

```sh
python3 -B examples/owner-declarations/prepare_example.py
```

This creates a project with an explicitly declared nested owner, a graph owner and
context input. It checks CLI work listing, observer projection and project context.

## Review and handoff preparation

```sh
python3 -B examples/review-pilot/prepare_demo.py
```

This prepares a temporary review project containing intentionally questionable synthetic
comparison data and prints the local inspector command. It does not start the inspector.

## Reference-kernel inputs

The JSON files in this directory are small domain or record inputs for the standard-library
reference kernel. They are illustrative data, not expert contracts or universal defaults.
Use `python3 -B -m astra_harness --help` to inspect the available commands.
