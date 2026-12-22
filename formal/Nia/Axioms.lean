import Nia.Theorems
import Nia.Capability
-- Axiom audit: every main theorem must depend only on Lean's standard axioms
-- (propext, Classical.choice, Quot.sound) and never on sorryAx.
#print axioms Nia.execute_containment
#print axioms Nia.execute_confinement
#print axioms Nia.authorize_allow_admitted
#print axioms Nia.execute_failed_last
#print axioms Nia.runAction_invoked_allow
#print axioms Nia.authorize_allow_covered
#print axioms Nia.deny_of_missing
#print axioms Nia.authorize_fn_none_of_ne_allow
#print axioms Nia.loadOk_never_denied_for_capability
#print axioms Nia.loadOk_judgment_has_condition
#print axioms Nia.allow_mono
#print axioms Nia.missing_mono
#print axioms Nia.chain_leaf_narrows_root
#print axioms Nia.delegated_run_within_root
