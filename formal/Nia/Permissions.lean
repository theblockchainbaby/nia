/-!
# Nia.Permissions

Executable model of `nia/runtime/permissions.py`.

A permission is a string such as `imap:read` or `filesystem:write:~/.nia/briefs`.
A grant `g` covers a requirement `r` iff `g = r` or `g` starts with `r ++ ":"`
(`permissions.covers`). `missing required granted` is the list of requirements
no grant covers (`permissions.missing_permissions`).
-/

namespace Nia

/-- A permission string. Mirrors the untyped strings in the Python. -/
abbrev Perm := String

/-- `permissions.covers(grant, requirement)`. -/
def covers (grant req : Perm) : Bool :=
  grant == req || (req ++ ":").isPrefixOf grant

/-- `permissions.missing_permissions(impl, granted)`, with the impl already
resolved to its requirement list by `required_for_impl`. -/
def missing (required granted : List Perm) : List Perm :=
  required.filter fun r => !(granted.any fun g => covers g r)

/-- A requirement is covered when some grant covers it. -/
def Covered (granted : List Perm) (r : Perm) : Prop :=
  ∃ g ∈ granted, covers g r = true

theorem covers_refl (p : Perm) : covers p p = true := by
  simp [covers]

/-- `missing` is empty exactly when every requirement is covered. -/
theorem missing_nil_iff (required granted : List Perm) :
    missing required granted = [] ↔ ∀ r ∈ required, Covered granted r := by
  unfold missing Covered
  rw [List.filter_eq_nil_iff]
  constructor
  · intro h r hr
    have := h r hr
    simp only [Bool.not_eq_true'] at this
    simpa using this
  · intro h r hr
    have := h r hr
    simp only [Bool.not_eq_true']
    simpa using this

/-- Adding a grant never creates a new missing requirement (monotonicity). -/
theorem missing_mono (required granted : List Perm) (g : Perm) :
    ∀ r, r ∈ missing required (g :: granted) → r ∈ missing required granted := by
  intro r hr
  unfold missing at *
  rw [List.mem_filter] at *
  obtain ⟨hmem, hnone⟩ := hr
  refine ⟨hmem, ?_⟩
  simp only [Bool.not_eq_true', List.any_cons, Bool.or_eq_false_iff] at hnone ⊢
  exact hnone.2

end Nia
