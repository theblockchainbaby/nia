import Nia.Permissions
import Nia.Monitor
import Nia.Executor
import Nia.Manifest
/-!
# Nia.Theorems

The containment theorems. Every statement is about the executable model in
`Nia.Monitor`, `Nia.Executor`, and `Nia.Manifest`, which mirrors
`nia/runtime/{permissions,monitor,executor,manifest}.py`. The correspondence
is by inspection (each definition names the Python function it models); a
mechanized refinement from the Python is out of scope for this artifact.

Main results:

* `authorize_fn_none_of_ne_allow`: DENY and SKIP never carry a callable.
* `authorize_allow_covered`: ALLOW implies every required permission is covered
  by a grant (the capability check cannot be bypassed by the gates).
* `deny_of_missing`: an uncovered requirement is denied regardless of the gates
  (capability is decided before `when` / `condition`).
* `runAction_invoked_allow`: the executor invokes an implementation only when
  the monitor returned ALLOW (mandatory mediation).
* `execute_containment`: in any run, every invoked action's requirements are
  covered by the worker's grants. This is the containment theorem.
* `execute_failed_last`: a FAILED result (including a DENY) is always the last
  result of a run; nothing is invoked after a containment event.
* `loadOk_never_denied`: a manifest that passes load-time validation is never
  denied at dispatch for a capability reason, for any context.
* `missing_mono`: granting more never turns an ALLOW into a DENY.
-/

namespace Nia

variable {Ctx Callable : Type} (admits : Perm → Demand → Bool)

/-- DENY and SKIP carry no callable. The invariant the executor depends on. -/
theorem authorize_fn_none_of_ne_allow (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize admits resolve a ctx granted).outcome ≠ .allow →
    (authorize admits resolve a ctx granted).fn = none := by
  unfold authorize
  split <;> (try split) <;> (try split) <;> (try split) <;> simp_all

/-- ALLOW implies the capability check passed. -/
theorem authorize_allow_missing_nil (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize admits resolve a ctx granted).outcome = .allow →
    missing a.required granted = [] := by
  unfold authorize
  split <;> (try split) <;> (try split) <;> (try split) <;> simp_all

/-- ALLOW implies the resource check passed. -/
theorem authorize_allow_unadmitted_nil (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize admits resolve a ctx granted).outcome = .allow →
    unadmitted admits (a.demands ctx) granted = [] := by
  unfold authorize
  split <;> (try split) <;> (try split) <;> (try split) <;> simp_all

/-- ALLOW implies every concrete demand of this dispatch is admitted by some
grant (resource confinement cannot be bypassed). -/
theorem authorize_allow_admitted (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize admits resolve a ctx granted).outcome = .allow →
    ∀ d ∈ a.demands ctx, Admitted admits granted d := by
  intro h
  exact (unadmitted_nil_iff admits _ _).mp
    (authorize_allow_unadmitted_nil admits resolve a ctx granted h)

/-- A dispatch is never allowed while one of its demands is unadmitted. -/
theorem not_allow_of_unadmitted (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    unadmitted admits (a.demands ctx) granted ≠ [] →
    (authorize admits resolve a ctx granted).outcome ≠ .allow := by
  intro h hallow
  exact h (authorize_allow_unadmitted_nil admits resolve a ctx granted hallow)

/-- ALLOW implies every required permission is covered by some grant. -/
theorem authorize_allow_covered (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize admits resolve a ctx granted).outcome = .allow →
    ∀ r ∈ a.required, Covered granted r := by
  intro h
  exact (missing_nil_iff _ _).mp (authorize_allow_missing_nil admits resolve a ctx granted h)

/-- Capability is decided before the gates: an uncovered requirement is a DENY
for every context, whatever `when` and `condition` say. -/
theorem deny_of_missing (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    missing a.required granted ≠ [] →
    (authorize admits resolve a ctx granted).outcome = .deny := by
  intro h
  unfold authorize
  simp [h]

/-- A resolved callable is returned only on ALLOW, and it is exactly what
`resolve` produced for the action's impl. -/
theorem authorize_fn_eq_resolve (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize admits resolve a ctx granted).outcome = .allow →
    (authorize admits resolve a ctx granted).fn = resolve a.impl := by
  unfold authorize
  split <;> (try split) <;> (try split) <;> (try split) <;> simp_all

/-- Mandatory mediation: the executor invokes an implementation only when the
monitor returned ALLOW for that action. -/
theorem runAction_invoked_allow (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (runAction admits resolve invoke a ctx granted).invoked = true →
    (authorize admits resolve a ctx granted).outcome = .allow := by
  unfold runAction
  generalize hd : authorize admits resolve a ctx granted = d
  obtain ⟨o, _, fn⟩ := d
  cases o <;> cases fn <;> simp [dispatch]

/-- The audit record on a result is the monitor's decision, not a copy that
could drift: the result's `outcome` equals the decision's `outcome`. -/
theorem runAction_outcome_eq (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (runAction admits resolve invoke a ctx granted).outcome =
      (authorize admits resolve a ctx granted).outcome := by
  unfold runAction
  generalize hd : authorize admits resolve a ctx granted = d
  obtain ⟨o, _, fn⟩ := d
  cases o <;> cases fn <;> simp [dispatch]

/-- Every invoked action has all its requirements covered by the grants. -/
theorem runAction_invoked_covered (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (runAction admits resolve invoke a ctx granted).invoked = true →
    ∀ r ∈ a.required, Covered granted r :=
  fun h => authorize_allow_covered admits resolve a ctx granted
    (runAction_invoked_allow admits resolve invoke a ctx granted h)

/-- Every invoked action has all its demands, in the context it ran in,
admitted by the grants. -/
theorem runAction_invoked_admitted (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (runAction admits resolve invoke a ctx granted).invoked = true →
    ∀ d ∈ a.demands ctx, Admitted admits granted d :=
  fun h => authorize_allow_admitted admits resolve a ctx granted
    (runAction_invoked_allow admits resolve invoke a ctx granted h)

/-- The result of running an action names that action. -/
theorem runAction_actionId (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (runAction admits resolve invoke a ctx granted).actionId = a.id := by
  unfold runAction
  generalize authorize admits resolve a ctx granted = d
  obtain ⟨o, _, fn⟩ := d
  cases o <;> cases fn <;> rfl

/-- Every result of a run comes from running some action of the manifest, in
some context reached during the run. -/
theorem execute_mem (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool) (step : Ctx → ActionResult → Ctx)
    (granted : List Perm) :
    ∀ (actions : List (Action Ctx)) (ctx : Ctx) (r : ActionResult),
      r ∈ execute admits resolve invoke step granted actions ctx →
      ∃ a ∈ actions, ∃ c : Ctx, r = runAction admits resolve invoke a c granted := by
  intro actions
  induction actions with
  | nil => intro ctx r h; simp [execute] at h
  | cons a rest ih =>
    intro ctx r h
    simp only [execute] at h
    split at h
    · simp at h
      exact ⟨a, List.mem_cons_self .., ctx, h⟩
    · rcases List.mem_cons.mp h with h | h
      · exact ⟨a, List.mem_cons_self .., ctx, h⟩
      · obtain ⟨a', ha', c, hc⟩ := ih _ r h
        exact ⟨a', List.mem_cons_of_mem _ ha', c, hc⟩

/-- **Containment.** In any run of any manifest, every action that the executor
actually invoked has all of its required permissions covered by the worker's
grants. No context, gate, or resolution outcome can produce an invocation
outside the granted capability set. -/
theorem execute_containment (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool) (step : Ctx → ActionResult → Ctx)
    (granted : List Perm) (actions : List (Action Ctx)) (ctx : Ctx) :
    ∀ r ∈ execute admits resolve invoke step granted actions ctx,
      r.invoked = true →
      ∃ a ∈ actions, r.actionId = a.id ∧ ∀ p ∈ a.required, Covered granted p := by
  intro r hr hinv
  obtain ⟨a, ha, c, rfl⟩ := execute_mem admits resolve invoke step granted actions ctx r hr
  exact ⟨a, ha, runAction_actionId .., runAction_invoked_covered admits resolve invoke a c granted hinv⟩

/-- **Confinement.** In any run of any manifest, every action that the executor
actually invoked had, in the context it was dispatched in, every one of its
concrete demands admitted by a grant, as well as its requirements covered. No
input a run computes can steer an invocation outside the granted resources. -/
theorem execute_confinement (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool) (step : Ctx → ActionResult → Ctx)
    (granted : List Perm) (actions : List (Action Ctx)) (ctx : Ctx) :
    ∀ r ∈ execute admits resolve invoke step granted actions ctx,
      r.invoked = true →
      ∃ a ∈ actions, ∃ c : Ctx, r.actionId = a.id ∧
        (∀ p ∈ a.required, Covered granted p) ∧
        (∀ d ∈ a.demands c, Admitted admits granted d) := by
  intro r hr hinv
  obtain ⟨a, ha, c, rfl⟩ := execute_mem admits resolve invoke step granted actions ctx r hr
  exact ⟨a, ha, c, runAction_actionId ..,
    runAction_invoked_covered admits resolve invoke a c granted hinv,
    runAction_invoked_admitted admits resolve invoke a c granted hinv⟩

/-- A FAILED result is the last result of the run: after a DENY (or any other
failure) nothing further is dispatched, let alone invoked. -/
theorem execute_failed_last (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool) (step : Ctx → ActionResult → Ctx)
    (granted : List Perm) :
    ∀ (actions : List (Action Ctx)) (ctx : Ctx) (l₁ l₂ : List ActionResult)
      (r : ActionResult),
      execute admits resolve invoke step granted actions ctx = l₁ ++ r :: l₂ →
      r.status = .failed → l₂ = [] := by
  intro actions
  induction actions with
  | nil => intro ctx l₁ l₂ r h; simp [execute] at h
  | cons a rest ih =>
    intro ctx l₁ l₂ r h hf
    simp only [execute] at h
    split at h
    · -- the run is the single-element list [r₀]
      cases l₁ with
      | nil => simp at h; exact h.2
      | cons x xs => simp at h
    · rename_i hnf
      cases l₁ with
      | nil =>
        simp at h
        obtain ⟨hr, _⟩ := h
        subst hr
        exact absurd hf hnf
      | cons x xs =>
        simp at h
        exact ih _ xs l₂ r h.2 hf

/-- A denied action is never invoked, and its result is FAILED. -/
theorem runAction_deny (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize admits resolve a ctx granted).outcome = .deny →
    (runAction admits resolve invoke a ctx granted).invoked = false ∧
    (runAction admits resolve invoke a ctx granted).status = .failed := by
  intro h
  unfold runAction
  generalize hd : authorize admits resolve a ctx granted = d at h ⊢
  obtain ⟨o, _, fn⟩ := d
  cases o <;> cases fn <;> simp_all [dispatch]

/-- Load-time validation implies dispatch-time capability: a manifest that
passes `loadOk` is never denied for a capability reason, in any context. This
is the "asserts the same property again" remark in `monitor.py`, mechanized.
A loaded manifest can still be denied at dispatch for a resource reason, since
the targets depend on inputs that exist only at run time. -/
theorem loadOk_never_denied_for_capability (resolve : String → Option Callable)
    (m : Manifest Ctx) (hm : loadOk m = true) :
    ∀ a ∈ m.actions, ∀ ctx : Ctx,
      (authorize admits resolve a ctx m.granted).decidedBy ≠ "capability" := by
  intro a ha ctx
  unfold loadOk at hm
  simp only [Bool.and_eq_true, List.all_eq_true] at hm
  have hcov := hm.2 a ha
  simp only [List.isEmpty_iff] at hcov
  unfold authorize
  simp only [hcov, ne_eq, not_true_eq_false, ite_false]
  split <;> (try split) <;> (try split) <;> simp

/-- Load-time validation implies every judgment action carries a condition. -/
theorem loadOk_judgment_has_condition (m : Manifest Ctx) (hm : loadOk m = true) :
    ∀ a ∈ m.actions, a.kind = .judgment → a.condition.isSome = true := by
  intro a ha hk
  unfold loadOk at hm
  simp only [Bool.and_eq_true, List.all_eq_true] at hm
  have := hm.1 a ha
  unfold judgmentHasCondition at this
  cases hc : a.condition with
  | none => rw [hk, hc] at this; simp at this
  | some _ => rfl

/-- Granting more never turns an ALLOW into a DENY, for either reason. -/
theorem allow_mono (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) (g : Perm) :
    (authorize admits resolve a ctx granted).outcome ≠ .deny →
    (authorize admits resolve a ctx (g :: granted)).outcome ≠ .deny := by
  intro h
  have hm : missing a.required granted = [] := by
    by_cases hm : missing a.required granted = []
    · exact hm
    · exact absurd (deny_of_missing admits resolve a ctx granted hm) h
  have hm' : missing a.required (g :: granted) = [] := by
    rcases hx : missing a.required (g :: granted) with _ | ⟨x, xs⟩
    · rfl
    · have : x ∈ missing a.required granted :=
        missing_mono a.required granted g x (by rw [hx]; exact List.mem_cons_self ..)
      rw [hm] at this
      simp at this
  have hu : unadmitted admits (a.demands ctx) granted = [] →
      unadmitted admits (a.demands ctx) (g :: granted) = [] := by
    intro hu
    rcases hx : unadmitted admits (a.demands ctx) (g :: granted) with _ | ⟨x, xs⟩
    · rfl
    · have : x ∈ unadmitted admits (a.demands ctx) granted :=
        unadmitted_mono admits (a.demands ctx) granted g x
          (by rw [hx]; exact List.mem_cons_self ..)
      rw [hu] at this
      simp at this
  unfold authorize at h ⊢
  simp only [hm, hm', ne_eq, not_true_eq_false, ite_false] at h ⊢
  by_cases hw : a.when ctx = false
  · simp [hw]
  · by_cases hc : conditionOk a ctx = false
    · simp [hw, hc]
    · by_cases hun : unadmitted admits (a.demands ctx) granted = []
      · simp [hw, hc, hu hun]
      · simp [hw, hc, hun] at h

end Nia
