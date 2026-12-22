import Nia.Monitor
/-!
# Nia.Executor

Executable model of `nia/runtime/executor.py`.

`runAction` obtains a callable only through `authorize`, and invokes it only on
ALLOW with a resolved callable. `execute` runs actions in order, threads the
context forward, and stops at the first FAILED result (a DENY is a FAILED
result, so a containment event halts the run).

Invocation itself is abstract: `invoke : Callable → Ctx → Bool` returns whether
the call succeeded. Its side effects are outside the model; what the model
tracks is *whether* it was invoked, which is what the containment theorem is
about.
-/

namespace Nia

inductive Status
  | success
  | failed
  | skipped
  deriving DecidableEq, Repr

/-- `types.ActionResult`, reduced to what the theorems need. `invoked` is true
iff the executor actually called the implementation. `outcome` is the audit
record of the monitor's decision. -/
structure ActionResult where
  actionId : String
  status   : Status
  invoked  : Bool
  outcome  : Outcome
  deriving Repr

/-- The executor's handling of a monitor decision: invoke only on ALLOW with a
resolved callable. DENY is a FAILED result (containment event); SKIP is SKIPPED. -/
def dispatch {Ctx Callable : Type} (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (d : Decision Callable) : ActionResult :=
  match d.outcome, d.fn with
  | .deny, _       => ⟨a.id, .failed, false, .deny⟩
  | .skip, _       => ⟨a.id, .skipped, false, .skip⟩
  | .allow, none   => ⟨a.id, .failed, false, .allow⟩
  | .allow, some f => ⟨a.id, if invoke f ctx then .success else .failed, true, .allow⟩

/-- `executor._run_action`: the only way to obtain a decision is `authorize`. -/
def runAction {Ctx Callable : Type} (admits : Perm → Demand → Bool)
    (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) : ActionResult :=
  dispatch invoke a ctx (authorize admits resolve a ctx granted)

/-- `executor.execute`: sequential, context threaded by `step`, stop on the
first FAILED result. -/
def execute {Ctx Callable : Type} (admits : Perm → Demand → Bool)
    (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool) (step : Ctx → ActionResult → Ctx)
    (granted : List Perm) : List (Action Ctx) → Ctx → List ActionResult
  | [], _ => []
  | a :: rest, ctx =>
    let r := runAction admits resolve invoke a ctx granted
    if r.status = .failed then [r]
    else r :: execute admits resolve invoke step granted rest (step ctx r)

end Nia
