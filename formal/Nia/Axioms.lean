import Nia.Theorems
-- Axiom audit: every main theorem must depend only on Lean's standard axioms
-- (propext, Classical.choice, Quot.sound) and never on sorryAx.
#print axioms Nia.execute_containment
#print axioms Nia.execute_failed_last
#print axioms Nia.runAction_invoked_allow
#print axioms Nia.authorize_allow_covered
#print axioms Nia.deny_of_missing
#print axioms Nia.authorize_fn_none_of_ne_allow
#print axioms Nia.loadOk_never_denied
#print axioms Nia.loadOk_judgment_has_condition
#print axioms Nia.allow_mono
#print axioms Nia.missing_mono
