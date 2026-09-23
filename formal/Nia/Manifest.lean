import Nia.Monitor
/-!
# Nia.Manifest

The two load-time invariants `nia/runtime/manifest.py` enforces, as a
decidable predicate on a manifest. `load` raises `ManifestError` unless
`loadOk` holds:

- every judgment action has a condition (the cost-guard contract);
- every action's requirements are covered by the worker's `permissions:` block.
-/

namespace Nia

structure Manifest (Ctx : Type) where
  name    : String
  granted : List Perm
  actions : List (Action Ctx)

def judgmentHasCondition {Ctx : Type} (a : Action Ctx) : Bool :=
  match a.kind, a.condition with
  | .judgment, none => false
  | _, _ => true

/-- `manifest.load` succeeds iff this holds. -/
def loadOk {Ctx : Type} (m : Manifest Ctx) : Bool :=
  m.actions.all judgmentHasCondition
  && m.actions.all fun a => (missing a.required m.granted).isEmpty

end Nia
