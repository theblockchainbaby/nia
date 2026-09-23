import Nia.Permissions
/-!
# Nia.Monitor

Executable model of `nia/runtime/monitor.py`, the reference monitor.

`authorize` mirrors `authorize_action` step for step:

1. capability: if any required permission is uncovered, DENY (containment event);
2. `when` gate: if false, SKIP;
3. `condition` gate, judgment steps only: if false, SKIP;
4. ALLOW, and only now is the implementation resolved.

The model abstracts three things the Python computes from strings:
- `required_for_impl(action.impl)` becomes the field `Action.required`;
- `condition.evaluate(expr, ctx)` becomes a Boolean function of an abstract
  context `Ctx`;
- `_resolve_impl` becomes a parameter `resolve : String → Option Callable`,
  which may fail (return `none`), exactly as the Python may raise.
-/

namespace Nia

inductive ActionKind
  | deterministic
  | judgment
  deriving DecidableEq, Repr

/-- One action of a worker manifest (`types.Action`), with the impl's
requirement set precomputed and the gates as functions of the context. -/
structure Action (Ctx : Type) where
  id        : String
  kind      : ActionKind
  impl      : String
  required  : List Perm
  «when»    : Ctx → Bool
  condition : Option (Ctx → Bool)

inductive Outcome
  | allow
  | skip
  | deny
  deriving DecidableEq, Repr

/-- `monitor.Decision`. `fn` is present only on ALLOW with successful resolution. -/
structure Decision (Callable : Type) where
  outcome   : Outcome
  decidedBy : String
  fn        : Option Callable

/-- `condition` gate: judgment steps must pass their condition; deterministic
steps have no condition gate. -/
def conditionOk {Ctx : Type} (a : Action Ctx) (ctx : Ctx) : Bool :=
  match a.kind, a.condition with
  | .judgment, some c => c ctx
  | _, _ => true

/-- `monitor.authorize_action`. The single authorization chokepoint. -/
def authorize {Ctx Callable : Type} (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) : Decision Callable :=
  if missing a.required granted ≠ [] then
    ⟨.deny, "capability", none⟩
  else if a.when ctx = false then
    ⟨.skip, "when", none⟩
  else if conditionOk a ctx = false then
    ⟨.skip, "condition", none⟩
  else
    ⟨.allow, "ok", resolve a.impl⟩

end Nia
