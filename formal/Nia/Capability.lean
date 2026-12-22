import Nia.Theorems
/-!
# Nia.Capability

Model of delegation in `nia/runtime/capability.py`, and the theorem that
delegation cannot amplify authority.

A capability token is a chain of links. Each link carries the grants of one
holder: the root link is the worker a run started from, and every later link
is a worker that was called with grants handed down by the link before it.
`capability.verify` accepts a chain only if every link narrows the link before
it. That check is `ValidChain` here. The grants a run executes under are those
of the last link, `leaf`.

What is abstract:

- `narrows : Perm → Perm → Bool` is `permissions.narrows`, the attenuation
  order on grants. The Python compares paths, hosts, and labels. The model
  assumes only that it is reflexive and transitive.
- `admits` is `permissions.admits`, as in `Nia.Monitor`. The model assumes a
  narrower grant admits no more than the grant it narrows, and likewise for
  `covers` on the requirements actually used.

These three assumptions are hypotheses of the theorems, stated explicitly.
They are checked against the Python on a finite universe by
`tests/test_capabilities.py` (`test_narrows_is_reflexive_and_transitive`,
`test_narrower_grant_never_admits_more`,
`test_narrower_grant_never_covers_more`). They are not proved about the string
functions.

What is not modeled: the HMAC seal that makes a chain unforgeable from data
(a cryptographic assumption), and the nested call by which the executor starts
the called worker. The theorem is about what a run under the leaf grants can
invoke, for any valid chain.
-/

namespace Nia

variable {Ctx Callable : Type}

/-- Every grant of `child` narrows some grant of `parent`. This is the check
`capability.attenuate` makes before deriving a token, and `capability.verify`
makes again for every link. -/
def NarrowsAll (narrows : Perm → Perm → Bool) (child parent : List Perm) : Prop :=
  ∀ g ∈ child, ∃ p ∈ parent, narrows g p = true

/-- A chain of delegations below `root`, each link narrowing the one before.
`capability.verify` accepts exactly these (given a good seal). -/
def ValidChain (narrows : Perm → Perm → Bool) : List Perm → List (List Perm) → Prop
  | _, [] => True
  | parent, child :: rest => NarrowsAll narrows child parent ∧ ValidChain narrows child rest

/-- The grants of the last link: what the run at the end of the chain holds. -/
def leaf : List Perm → List (List Perm) → List Perm
  | root, [] => root
  | _, child :: rest => leaf child rest

theorem narrowsAll_refl (narrows : Perm → Perm → Bool)
    (hrefl : ∀ g, narrows g g = true) (gs : List Perm) :
    NarrowsAll narrows gs gs :=
  fun g hg => ⟨g, hg, hrefl g⟩

theorem narrowsAll_trans (narrows : Perm → Perm → Bool)
    (htrans : ∀ a b c, narrows a b = true → narrows b c = true → narrows a c = true)
    {a b c : List Perm} (hab : NarrowsAll narrows a b) (hbc : NarrowsAll narrows b c) :
    NarrowsAll narrows a c := by
  intro g hg
  obtain ⟨p, hp, hgp⟩ := hab g hg
  obtain ⟨q, hq, hpq⟩ := hbc p hp
  exact ⟨q, hq, htrans g p q hgp hpq⟩

/-- However long a valid chain is, every grant at its end narrows a grant at
its root. Attenuation composes; there is no sequence of delegations that
arrives at something the root did not hold. -/
theorem chain_leaf_narrows_root (narrows : Perm → Perm → Bool)
    (hrefl : ∀ g, narrows g g = true)
    (htrans : ∀ a b c, narrows a b = true → narrows b c = true → narrows a c = true) :
    ∀ (chain : List (List Perm)) (root : List Perm),
      ValidChain narrows root chain → NarrowsAll narrows (leaf root chain) root := by
  intro chain
  induction chain with
  | nil => intro root _; exact narrowsAll_refl narrows hrefl root
  | cons child rest ih =>
    intro root hv
    simp only [ValidChain] at hv
    simp only [leaf]
    exact narrowsAll_trans narrows htrans (ih child hv.2) hv.1

/-- A demand admitted under narrower grants is admitted under the wider ones. -/
theorem admitted_of_narrowsAll (admits : Perm → Demand → Bool)
    (narrows : Perm → Perm → Bool)
    (hadm : ∀ g g0 d, narrows g g0 = true → admits g d = true → admits g0 d = true)
    {child parent : List Perm} (h : NarrowsAll narrows child parent) (d : Demand) :
    Admitted admits child d → Admitted admits parent d := by
  rintro ⟨g, hg, hgd⟩
  obtain ⟨p, hp, hgp⟩ := h g hg
  exact ⟨p, hp, hadm g p d hgp hgd⟩

/-- **No amplification.** Take any worker at the end of any valid delegation
chain. Every action it actually invokes has its requirements covered, and its
concrete demands admitted, by the grants of the root worker. Delegation can
hand authority down and narrow it. It cannot create any. -/
theorem delegated_run_within_root (admits : Perm → Demand → Bool)
    (narrows : Perm → Perm → Bool)
    (hrefl : ∀ g, narrows g g = true)
    (htrans : ∀ a b c, narrows a b = true → narrows b c = true → narrows a c = true)
    (hadm : ∀ g g0 d, narrows g g0 = true → admits g d = true → admits g0 d = true)
    (resolve : String → Option Callable)
    (invoke : Callable → Ctx → Bool) (step : Ctx → ActionResult → Ctx)
    (root : List Perm) (chain : List (List Perm)) (hv : ValidChain narrows root chain)
    (actions : List (Action Ctx)) (ctx : Ctx)
    (hcov : ∀ a ∈ actions, ∀ g g0, narrows g g0 = true →
      ∀ r ∈ a.required, covers g r = true → covers g0 r = true) :
    ∀ r ∈ execute admits resolve invoke step (leaf root chain) actions ctx,
      r.invoked = true →
      ∃ a ∈ actions, ∃ c : Ctx, r.actionId = a.id ∧
        (∀ p ∈ a.required, Covered root p) ∧
        (∀ d ∈ a.demands c, Admitted admits root d) := by
  intro r hr hinv
  obtain ⟨a, ha, c, hid, hreq, hdem⟩ :=
    execute_confinement admits resolve invoke step (leaf root chain) actions ctx r hr hinv
  have hn := chain_leaf_narrows_root narrows hrefl htrans chain root hv
  refine ⟨a, ha, c, hid, ?_, ?_⟩
  · intro p hp
    obtain ⟨g, hg, hgp⟩ := hreq p hp
    obtain ⟨g0, hg0, hgg0⟩ := hn g hg
    exact ⟨g0, hg0, hcov a ha g g0 hgg0 p hp hgp⟩
  · intro d hd
    exact admitted_of_narrowsAll admits narrows hadm hn d (hdem d hd)

end Nia
