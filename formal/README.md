# Nia formal model

A machine-checked model of Nia's reference monitor and executor, with the
containment theorem proved in Lean 4. No Mathlib; core Lean only, so it
builds from a clean checkout in seconds.

```bash
cd formal
lake build            # checks every theorem
lake env lean Nia/Axioms.lean   # prints the axioms each theorem depends on
```

Toolchain: `leanprover/lean4:v4.34.0` (pinned in `lean-toolchain`; `elan` installs it).

## What is proved

All statements are in `Nia/Theorems.lean`. The main one:

**Containment** (`execute_containment`). For any manifest, any context, any
implementation resolver, and any invocation behaviour: every action that the
executor actually invokes during a run has all of its required permissions
covered by the worker's granted permissions. No gate, context, or resolution
outcome can produce an invocation outside the granted capability set.

Supporting theorems:

| Theorem | Statement | Python it pins down |
|---|---|---|
| `authorize_fn_none_of_ne_allow` | DENY and SKIP never carry a callable | `monitor.py` docstring invariant |
| `authorize_allow_covered` | ALLOW implies every required permission is covered | `authorize_action` step 1 |
| `deny_of_missing` | An uncovered requirement is DENY in every context; gates cannot override it | "capability is checked before the gates" |
| `authorize_fn_eq_resolve` | The callable returned on ALLOW is exactly `resolve impl` | `_resolve_impl` is the only route |
| `runAction_invoked_allow` | The executor invokes an impl only when the monitor said ALLOW | `_run_action` mandatory mediation |
| `runAction_outcome_eq` | The audit record on a result is the monitor's decision | `ActionResult.audit` |
| `runAction_deny` | A denied action is not invoked and its result is FAILED | "a denial is a containment event" |
| `execute_failed_last` | A FAILED result (including DENY) is the last result of a run | "stop on first hard failure" |
| `loadOk_never_denied` | A manifest that passes load-time validation is never denied at dispatch for capability, in any context | `manifest.py` load check vs `monitor.py` "asserts the same property again" |
| `loadOk_judgment_has_condition` | Every judgment action in a loaded manifest has a condition | the cost-guard contract in `manifest.py` |
| `missing_mono`, `allow_mono` | Granting more permissions never turns ALLOW into DENY | `permissions.covers` monotonicity |
| `missing_nil_iff` | `missing = []` iff every requirement is covered | `permissions.missing_permissions` |

Every theorem depends only on Lean's standard axioms (`propext`,
`Classical.choice`, `Quot.sound`). There is no `sorry`.

## What is modeled, and how faithfully

| Lean | Python | Abstraction |
|---|---|---|
| `Nia/Permissions.lean` | `nia/runtime/permissions.py` | `covers` and `missing` are transcribed directly. `required_for_impl` becomes the `Action.required` field (the table lookup is data, not logic). |
| `Nia/Monitor.lean` | `nia/runtime/monitor.py` | `authorize` mirrors `authorize_action` step for step. `condition.evaluate(expr, ctx)` becomes a Boolean function of an abstract context. `_resolve_impl` becomes a parameter that may return `none`, matching the Python's try/except. |
| `Nia/Executor.lean` | `nia/runtime/executor.py` | `dispatch` and `runAction` mirror `_run_action`. `execute` is sequential, threads the context through a `step` function, stops on the first FAILED. Input rendering, timestamps, and persistence are omitted; they do not affect authorization. |
| `Nia/Manifest.lean` | `nia/runtime/manifest.py` | Only the two load-time invariants, as a decidable predicate `loadOk`. YAML parsing is omitted. |

## What is not proved (scope, stated plainly)

- **The theorems are about the Lean model, not the Python source.** The
  correspondence is by inspection: each Lean definition names the Python
  function it models and the structure is one-to-one. A mechanized refinement
  proof connecting the two does not exist yet. That gap is the Phase I research
  question, not a footnote.
- **Permission strings are opaque.** The model proves that dispatch respects
  the `covers` relation. It does not prove that a builtin tagged `imap:read`
  only reads IMAP. Enforcing that at the syscall boundary is the sandboxing
  work the Python docstring already calls "Phase II research".
- **`when` and `condition` are uninterpreted.** They are arbitrary Boolean
  functions of the context. The theorems hold for all of them, which is the
  point: containment does not depend on what the gates compute.
- **Side effects of invocation are abstract.** The model tracks whether an
  implementation was invoked, not what it did.

## Why this exists

The NSF SBIR reviewers' question was whether this team can deliver a
mechanized containment result for an LLM-in-the-loop runtime. This directory
is the first increment of that answer: the monitor's core invariant, stated
and checked, in a form anyone can rebuild. The Phase I proposal extends it
downward (refinement to the executable) and outward (the model-in-the-loop
judgment step and its cost-guard contract).
