# Portable design constraints

This page lists the design constraints Counterfoil applies so that its mechanisms work across unrelated projects. Each constraint says what Counterfoil does and where that behavior stops. A reusable mechanism names its inputs, deciding rule, owner and limits. A project name, directory layout, metric or tool is not a universal policy.

| Constraint | Application behavior | Limit |
|---|---|---|
| Preserve ownership | Explicit declarations bind existing files; missing primitives use local fallback storage | A binding does not import unknown schemas or authorize writes |
| Make coverage visible | Supported work survives alongside individually reported unsupported inputs | A bounded list is not complete project coverage |
| Separate claims about capability | Required/declared capability inputs and associated call/load evidence remain distinct | Missing capture cannot prove absence of execution |
| Require informative comparisons when applicable | Compare canonical settings and declared baseline/event chronology | Valid chronology does not establish comparability or causal inference |
| Account at the shared resource boundary | Partition declared calls by connector/account/period while retaining lanes and free/billed/unknown basis | Partial capture cannot explain every external quota or bill |
| Preserve corrections | Keep prior assertions and declared supersession/review lineage | A correction does not automatically become reusable knowledge |
| Bind continuation to exact evidence | Pin sources, method and review; preserve required dependency closure and full-envelope budget | The system cannot detect an undeclared deciding dependency |
| Evaluate reuse where it occurs | Require declared fit, result and evidence for supplied learning checks | Citation alone is not demonstrated application or useful transfer |

`checks.applicable` can name `capabilities`, `comparisons`, `accounting` and `learning`. Counterfoil evaluates a family when its input is supplied or named. Missing input for a named family creates a material question. An undeclared family that is absent adds no obligation. An explicit `not_applicable` needs a reason and remains an owner assertion. Empty checks provide no domain coverage and no semantic certification.

Use the [check contract](../../session_tests/fixtures/assessment/README.md) for exact fields, the [adoption guide](../guide/adoption.md) for inputs and the [runnable examples](../../examples/README.md) for synthetic evidence. Domain acceptance and current connector health stay with the owner. For what checks prove overall, see [limits](limits.md).
