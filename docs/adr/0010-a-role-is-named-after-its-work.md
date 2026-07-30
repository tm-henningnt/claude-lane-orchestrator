# A Role is named after its work, and the operator owns the set

A Role name is a public interface. It is `--role` on the command line, and it
sits in copied configuration files and in shell scripts. This record states what
a Role is named after, who declares the set, and why one entry looks like a
counterexample.

## The report that prompted it

A consuming project read the Role Map and reported a gap. It needed to
disassemble a binary, recover constants and tables, then write a specification.
That work reasons, and it reads files across many turns.

The project found one Role on the reasoning axis, `planner`, and that Role sets
`single_pass = true`. It read the warning against `single_pass` on multi-turn
work, saw no other reasoning Role, and concluded that `lane` could not express
the work.

`lane` expressed it the whole time. `axis` and `single_pass` are independent
fields. `single_pass` is read in one place, `_width_lever_applies` in
`selection.py`, where it gates the second width lever of ADR 0005 and nothing
else. A Role with `axis = "reasoning"` and `single_pass = false` loads, selects
and dispatches. It forgoes the second width lever, which is the correct result
for work that runs many turns.

So the fault was in the documents. Four of them taught a set of four Roles, and
one of the four was a test that asserted the set by name. The example Role Map
covered every combination of axis and iteration except the one the project
needed. Nothing said the set was the operator's to extend.

## Decision

**A Role is named after its work.** `planner`, `implementer`, `reviewer`,
`analyst`. The name states what a Dispatch is for.

**The operator declares the set.** `lane` validates no Role name, and it will
not start. The example Role Map is a starting point, never a catalogue.

## The alternative we rejected

The other option was to name a Role after the shape of the selection it drives:
`reasoning-iterative`, `coding-vision`, `coding-cheap`. That set stays small,
and it is honest about what the fields do.

We rejected it because a Role carries the invariants of its work, and a shape
cannot carry one.

Consider frame diffing. An agent that cannot see the images cannot do the work,
so `requires_capabilities = ["vision"]` is a fact about the work and not a
preference of the caller. Put it in the Role and it holds on every Dispatch. Put
the caller in front of a set of shapes and the caller must derive the shape each
time, then pick `coding-vision` by hand. That is the same omission with more
steps, and it fails on the sixteenth Dispatch rather than the first.

Work-shaped names also let the set grow without a decision here. A shape-named
set is a vocabulary this project owns, so every new kind of work becomes a
request against this repository.

The cost of the decision is real and we accept it: the Map grows, one entry per
kind of work, and the operator maintains it.

## Why `bulk` stands

`bulk` reads like a counterexample. It appears to name a way of spending rather
than a kind of work, so a later reader may try to correct it.

Do not rename it. `bulk` names the shape and the stakes of the work: many
mechanical edits, low consequence for each one. That is a legitimate answer to
"what is this Dispatch for". Its `prefer = "free"` follows from the low stakes,
and not the other way round.

A rename also costs more than it returns. It touches `README.md`,
`examples/roles.toml`, `tests/test_config.py` and a comment in `ledger.py`. Then
it breaks every configuration file already copied from the example, in every
consuming project.

## Consequences

`CONTEXT.md` states that the operator owns the set, and it enumerates no Roles.

The example Role Map demonstrates the axes of variation. It does not try to
cover every kind of work. Two Roles were added to close the gap the report
found: `analyst`, which reasons across many turns, and `visual-reviewer`, which
reasons across many turns and requires `vision`.

A test may pin the contents of the example file, because other tests depend on
those contents. No test may assert a count of Roles, and no test name may state
one.

`README.md` shows the syntax of a field on a Role name that is plainly
fictional. A snippet never competes with a real entry in the example Map.
