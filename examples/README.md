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

## Evergreen runtime walkthrough

The runtime walkthrough is offline and provider-free:

```sh
python3 -B examples/runtime-scale/benchmark.py --fixture-only --json /tmp/counterfoil-runtime-fixture.json
```

It creates a deterministic temporary replica, checks entity/head/index counts, renders a
bounded page, and records no provider process or session. The command is structural evidence,
not a claim about provider delivery or total context capacity.

## Review and handoff preparation

```sh
python3 -B examples/review-pilot/prepare_demo.py
```

This prepares a temporary review project containing intentionally questionable synthetic
comparison data and prints the local inspector command. It does not start the inspector.

## Reference-kernel inputs

The JSON files in this directory are small domain or record inputs for the standard-library
reference kernel. They are illustrative data, not expert contracts or universal defaults.
Use `python3 -B -m counterfoil_harness --help` to inspect the available commands.

The `review-pilot` candidate/promoted fields are deliberately legacy-v1 fixture data. They do
not describe runtime-v2 knowledge state or authorize reuse.
