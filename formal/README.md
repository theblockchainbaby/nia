# Nia formal model

A machine-checked model of Nia's reference monitor, executor, and delegation
chains, with the containment, confinement, and no amplification theorems proved
in Lean 4. No Mathlib; core Lean only, so it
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

**Confinement** (`execute_confinement`). Every action the executor invokes
had, in the context it was dispatched in, every concrete demand (the resolved
path, host, or worker name it is about to act on) admitted by a grant. No input
a run computes can steer an invocation outside the granted resources.

**No amplification** (`delegated_run_within_root`, in `Nia/Capability.lean`).
For any delegation chain in which every link narrows the link before it, every
action invoked by the worker at the end of the chain has its requirements
covered, and its demands admitted, by the grants of the worker at the root.
Delegation can hand authority down and narrow it. It cannot create any.

Supporting theorems:

| Theorem | Statement | Python it pins down |
|---|---|---|
| `authorize_fn_none_of_ne_allow` | DENY and SKIP never carry a callable | `monitor.py` docstring invariant |
| `authorize_allow_covered` | ALLOW implies every required permission is covered | `authorize_action` step 1 |
| `authorize_allow_admitted` | ALLOW implies every demand of the dispatch is admitted by a grant | `authorize_action` step 4 |
| `not_allow_of_unadmitted` | A dispatch with an unadmitted demand is never ALLOW | resource confinement |
| `deny_of_missing` | An uncovered requirement is DENY in every context; gates cannot override it | "capability is checked before the gates" |
| `authorize_fn_eq_resolve` | The callable returned on ALLOW is exactly `resolve impl` | `_resolve_impl` is the only route |
| `runAction_invoked_allow` | The executor invokes an impl only when the monitor said ALLOW | `_run_action` mandatory mediation |
| `runAction_outcome_eq` | The audit record on a result is the monitor's decision | `ActionResult.audit` |
| `runAction_deny` | A denied action is not invoked and its result is FAILED | "a denial is a containment event" |
| `execute_failed_last` | A FAILED result (including DENY) is the last result of a run | "stop on first hard failure" |
| `loadOk_never_denied_for_capability` | A manifest that passes load-time validation is never denied at dispatch for a capability reason, in any context. It can still be denied for a resource reason, which depends on run time inputs | `manifest.py` load check vs `monitor.py` "asserts the same property again" |
| `loadOk_judgment_has_condition` | Every judgment action in a loaded manifest has a condition | the cost-guard contract in `manifest.py` |
| `missing_mono`, `unadmitted_mono`, `allow_mono` | Granting more permissions never turns ALLOW into DENY, for either reason | monotonicity of `covers` and `admits` over the grant list |
| `missing_nil_iff` | `missing = []` iff every requirement is covered | `permissions.missing_permissions` |
| `unadmitted_nil_iff` | `unadmitted = []` iff every demand is admitted | `permissions.unadmitted` |
| `chain_leaf_narrows_root` | In a valid chain of any length, every grant at the end narrows a grant at the root | `capability.verify` checking every link |

Every theorem depends only on Lean's standard axioms (`propext`,
`Classical.choice`, `Quot.sound`). There is no `sorry`.

## What is modeled, and how faithfully

| Lean | Python | Abstraction |
|---|---|---|
| `Nia/Permissions.lean` | `nia/runtime/permissions.py` | `covers` and `missing` are transcribed directly. `required_for_impl` becomes the `Action.required` field (the table lookup is data, not logic). `unadmitted` is transcribed over an abstract `admits`; `demands_for` becomes the `Action.demands` field, a function of the context. |
| `Nia/Monitor.lean` | `nia/runtime/monitor.py` | `authorize` mirrors `authorize_action` step for step, including the resource check after the gates. Token verification and the `worker:` call path are not in `authorize`; see `Nia/Capability.lean`. `condition.evaluate(expr, ctx)` becomes a Boolean function of an abstract context. `_resolve_impl` becomes a parameter that may return `none`, matching the Python's try/except. |
| `Nia/Executor.lean` | `nia/runtime/executor.py` | `dispatch` and `runAction` mirror `_run_action`. `execute` is sequential, threads the context through a `step` function, stops on the first FAILED. Input rendering, timestamps, and persistence are omitted; they do not affect authorization. |
| `Nia/Manifest.lean` | `nia/runtime/manifest.py` | Only the two original load-time invariants, as a decidable predicate `loadOk`. YAML parsing, grant grammar, and the load time delegation checks are omitted. |
| `Nia/Capability.lean` | `nia/runtime/capability.py` | A token is its list of links, each a grant list. `ValidChain` is the narrowing check `verify` makes on every link. The grants a called worker runs under are `leaf`. The HMAC seal and the nested call are not modeled. |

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
- **`admits` and `narrows` are abstract.** The Python compares paths, hosts,
  and labels. The model takes the relations as parameters. Confinement holds
  for any `admits`. No amplification assumes three properties, stated as
  hypotheses of the theorem: `narrows` is reflexive and transitive, a narrower
  grant admits no more, and a narrower grant covers no more for the
  requirements in use. Those are tested against the Python on a finite universe
  (`tests/test_capabilities.py`), not proved about the string functions.
- **Demands are what the monitor computes, not what a builtin does.** The model
  proves the target handed to an implementation was admitted. It does not prove
  the implementation acts only on that target.
- **The seal is assumed.** That a chain cannot be forged from data rests on
  HMAC. The model starts from a chain that passed verification.
- **The nested call is not modeled.** The theorem covers a run under the grants
  at the end of any valid chain. It does not model the executor starting that
  run, the meet with the called worker's own manifest, or the cycle and depth
  limits.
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
