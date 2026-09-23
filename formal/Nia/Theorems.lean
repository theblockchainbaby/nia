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

variable {Ctx Callable : Type}

/-- DENY and SKIP carry no callable. The invariant the executor depends on. -/
theorem authorize_fn_none_of_ne_allow (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize resolve a ctx granted).outcome ≠ .allow →
    (authorize resolve a ctx granted).fn = none := by
  unfold authorize
  split <;> (try split) <;> (try split) <;> simp_all

/-- ALLOW implies the capability check passed. -/
theorem authorize_allow_missing_nil (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize resolve a ctx granted).outcome = .allow →
    missing a.required granted = [] := by
  unfold authorize
  split <;> (try split) <;> (try split) <;> simp_all

/-- ALLOW implies every required permission is covered by some grant. -/
theorem authorize_allow_covered (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize resolve a ctx granted).outcome = .allow →
    ∀ r ∈ a.required, Covered granted r := by
  intro h
  exact (missing_nil_iff _ _).mp (authorize_allow_missing_nil resolve a ctx granted h)

/-- Capability is decided before the gates: an uncovered requirement is a DENY
for every context, whatever `when` and `condition` say. -/
theorem deny_of_missing (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    missing a.required granted ≠ [] →
    (authorize resolve a ctx granted).outcome = .deny := by
  intro h
  unfold authorize
  simp [h]

/-- A resolved callable is returned only on ALLOW, and it is exactly what
`resolve` produced for the action's impl. -/
theorem authorize_fn_eq_resolve (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (authorize resolve a ctx granted).outcome = .allow →
    (authorize resolve a ctx granted).fn = resolve a.impl := by
  unfold authorize
  split <;> (try split) <;> (try split) <;> simp_all

/-- Mandatory mediation: the executor invokes an implementation only when the
monitor returned ALLOW for that action. -/
theorem runAction_invoked_allow (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (runAction resolve invoke a ctx granted).invoked = true →
    (authorize resolve a ctx granted).outcome = .allow := by
  unfold runAction
  generalize hd : authorize resolve a ctx granted = d
  obtain ⟨o, _, fn⟩ := d
  cases o <;> cases fn <;> simp [dispatch]

/-- The audit record on a result is the monitor's decision, not a copy that
could drift: the result's `outcome` equals the decision's `outcome`. -/
theorem runAction_outcome_eq (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (runAction resolve invoke a ctx granted).outcome =
      (authorize resolve a ctx granted).outcome := by
  unfold runAction
  generalize hd : authorize resolve a ctx granted = d
  obtain ⟨o, _, fn⟩ := d
  cases o <;> cases fn <;> simp [dispatch]

/-- Every invoked action has all its requirements covered by the grants. -/
theorem runAction_invoked_covered (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (runAction resolve invoke a ctx granted).invoked = true →
    ∀ r ∈ a.required, Covered granted r :=
  fun h => authorize_allow_covered resolve a ctx granted
    (runAction_invoked_allow resolve invoke a ctx granted h)

/-- The result of running an action names that action. -/
theorem runAction_actionId (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) :
    (runAction resolve invoke a ctx granted).actionId = a.id := by
  unfold runAction
  generalize authorize resolve a ctx granted = d
  obtain ⟨o, _, fn⟩ := d
  cases o <;> cases fn <;> rfl

/-- Every result of a run comes from running some action of the manifest, in
some context reached during the run. -/
theorem execute_mem (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool) (step : Ctx → ActionResult → Ctx)
    (granted : List Perm) :
    ∀ (actions : List (Action Ctx)) (ctx : Ctx) (r : ActionResult),
      r ∈ execute resolve invoke step granted actions ctx →
      ∃ a ∈ actions, ∃ c : Ctx, r = runAction resolve invoke a c granted := by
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
    ∀ r ∈ execute resolve invoke step granted actions ctx,
      r.invoked = true →
      ∃ a ∈ actions, r.actionId = a.id ∧ ∀ p ∈ a.required, Covered granted p := by
  intro r hr hinv
  obtain ⟨a, ha, c, rfl⟩ := execute_mem resolve invoke step granted actions ctx r hr
  exact ⟨a, ha, runAction_actionId .., runAction_invoked_covered resolve invoke a c granted hinv⟩

/-- A FAILED result is the last result of the run: after a DENY (or any other
failure) nothing further is dispatched, let alone invoked. -/
theorem execute_failed_last (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool) (step : Ctx → ActionResult → Ctx)
    (granted : List Perm) :
    ∀ (actions : List (Action Ctx)) (ctx : Ctx) (l₁ l₂ : List ActionResult)
      (r : ActionResult),
      execute resolve invoke step granted actions ctx = l₁ ++ r :: l₂ →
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
    (authorize resolve a ctx granted).outcome = .deny →
    (runAction resolve invoke a ctx granted).invoked = false ∧
    (runAction resolve invoke a ctx granted).status = .failed := by
  intro h
  unfold runAction
  generalize hd : authorize resolve a ctx granted = d at h ⊢
  obtain ⟨o, _, fn⟩ := d
  cases o <;> cases fn <;> simp_all [dispatch]

/-- Load-time validation implies dispatch-time capability: a manifest that
passes `loadOk` is never denied for a capability reason, in any context. This
is the "asserts the same property again" remark in `monitor.py`, mechanized. -/
theorem loadOk_never_denied (resolve : String → Option Callable)
    (m : Manifest Ctx) (hm : loadOk m = true) :
    ∀ a ∈ m.actions, ∀ ctx : Ctx,
      (authorize resolve a ctx m.granted).outcome ≠ .deny := by
  intro a ha ctx
  unfold loadOk at hm
  simp only [Bool.and_eq_true, List.all_eq_true] at hm
  have hcov := hm.2 a ha
  simp only [List.isEmpty_iff] at hcov
  unfold authorize
  simp only [hcov, ne_eq, not_true_eq_false, ite_false]
  split <;> (try split) <;> simp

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

/-- Granting more never turns an ALLOW into a DENY. -/
theorem allow_mono (resolve : String → Option Callable)
    (a : Action Ctx) (ctx : Ctx) (granted : List Perm) (g : Perm) :
    (authorize resolve a ctx granted).outcome ≠ .deny →
    (authorize resolve a ctx (g :: granted)).outcome ≠ .deny := by
  intro h
  by_cases hm : missing a.required granted = []
  · have hm' : missing a.required (g :: granted) = [] := by
      rcases hx : missing a.required (g :: granted) with _ | ⟨x, xs⟩
      · rfl
      · have : x ∈ missing a.required granted :=
          missing_mono a.required granted g x (by rw [hx]; exact List.mem_cons_self ..)
        rw [hm] at this
        simp at this
    unfold authorize
    simp only [hm', ne_eq, not_true_eq_false, ite_false]
    split <;> (try split) <;> simp
  · exact absurd (deny_of_missing resolve a ctx granted hm) h

end Nia
