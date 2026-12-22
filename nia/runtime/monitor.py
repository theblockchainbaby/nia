"""The reference monitor: the mandatory mediation layer for action dispatch.

Every action the executor runs passes through `authorize_action` first. It folds
the authorization questions into one decision, made BEFORE any implementation
is resolved or invoked:

  - Capability: is the presented authority genuine, and do its grants cover
    what this action's impl requires? If not, DENY. A denial is a containment
    event, not normal control flow.
  - Gates: does the `when` predicate hold, and for judgment steps the
    `condition`? If not, SKIP. A skip is normal control flow: the manifest
    allowed the action, runtime context says not now.
  - Resource: the action's inputs are rendered, the concrete targets it will
    act on are computed, and every target must lie inside a grant. If not,
    DENY. This runs after the gates because a gated action's inputs may not be
    meaningful, and before resolution so nothing runs unconfined.
  - Delegation, for `impl: worker:<name>` only: the grants handed to the called
    worker must narrow the caller's own, and must cover what the called worker
    needs. If not, DENY.

Only on ALLOW does the monitor resolve the implementation and return the
callable. DENY and SKIP carry no callable. That is the invariant the executor
depends on and the tests pin down:

    the executor can invoke an implementation only if the monitor returned
    ALLOW for that action.

An ALLOW also carries the rendered inputs the decision was made on. The
executor invokes with those and has no other way to render inputs, so the
target that was checked is the target the implementation receives.

Resolution lives here, not in the executor, on purpose. The executor has no
other route to a builtin callable, so a future bypass would have to reimplement
importlib resolution somewhere else, which is loud and reviewable instead of a
call to an innocent looking helper. Python cannot make this airtight, but it
makes a bypass obvious.

This is dispatch time mediation, defense in depth. It does not replace the load
time permission validation in manifest.py; it asserts the same property again at
the one point where an action actually runs.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from . import capability, condition, permissions
from .types import Action, ActionKind, WorkerManifest


class ImplError(RuntimeError):
    pass


class Outcome(str, Enum):
    ALLOW = "allow"   # authorized; carries the resolved callable
    SKIP = "skip"     # manifest allowed it, a gate says not now (normal flow)
    DENY = "deny"     # this dispatch is not authorized (containment event)


@dataclass
class Call:
    """An authorized call to another worker: its manifest, and the attenuated
    token it runs under. The called worker holds nothing else."""
    manifest: WorkerManifest
    capability: capability.Capability


@dataclass
class Decision:
    outcome: Outcome
    reason: str = ""
    # capability | when | condition | resource | delegation | ok
    decided_by: str = "ok"
    fn: Callable | None = None      # present iff ALLOW and resolution succeeded
    resolution_error: str | None = None
    audit: dict[str, Any] = field(default_factory=dict)
    # Present iff ALLOW: the rendered inputs the decision was made on.
    inputs: dict[str, Any] | None = None
    # Present iff ALLOW of a `worker:` impl that resolved.
    call: Call | None = None

    @property
    def allowed(self) -> bool:
        return self.outcome is Outcome.ALLOW


def authorize_action(action: Action, ctx: dict, *,
                     granted: capability.Capability | list[str]) -> Decision:
    """The single authorization chokepoint.

    `granted` is the authority the dispatch runs under. The executor always
    passes a capability token, which is verified here. A plain list of grants
    is accepted from direct callers and is treated as the root of authority.

    Returns a Decision. Only an ALLOW outcome carries a resolved callable; DENY
    and SKIP carry none. Capability is checked before the gates, because a denial
    is a containment decision that precedes the question of whether it is time to
    run.
    """
    required = sorted(permissions.required_for_impl(action.impl))
    chain: list[dict] | None = None
    token_error: str | None = None
    if isinstance(granted, capability.Capability):
        chain = granted.describe()
        try:
            grants = list(capability.verify(granted))
        except capability.CapabilityError as e:
            grants, token_error = [], str(e)
    else:
        grants = list(granted)
    granted_sorted = sorted(set(grants))
    demands: list[permissions.Demand] = []

    def _audit(outcome: Outcome, decided_by: str, reason: str) -> dict:
        record: dict[str, Any] = {
            "outcome": outcome.value,
            "decided_by": decided_by,
            "required": required,
            "granted": granted_sorted,
            "reason": reason,
        }
        if demands:
            record["demands"] = [f"{d.requirement} on {d.target}" for d in demands]
        if chain is not None and len(chain) > 1:
            record["chain"] = chain
        return record

    def _deny(decided_by: str, reason: str) -> Decision:
        return Decision(Outcome.DENY, reason=reason, decided_by=decided_by,
                        audit=_audit(Outcome.DENY, decided_by, reason))

    # 1. Capability. A denial is a containment event, evaluated before the gates.
    if token_error is not None:
        return _deny("capability", f"capability token rejected: {token_error}")
    missing = permissions.missing_permissions(action.impl, grants)
    if missing:
        return _deny("capability", (
            f"action {action.id!r} impl {action.impl!r} requires "
            f"{sorted(missing)}, not granted by the worker"
        ))

    # 2. `when` gate, all kinds. A failed gate is a SKIP, not a denial.
    if not condition.evaluate(action.when, ctx):
        reason = f"when={action.when!r} evaluated false"
        return Decision(Outcome.SKIP, reason=reason, decided_by="when",
                        audit=_audit(Outcome.SKIP, "when", reason))

    # 3. `condition` gate, judgment steps only.
    if action.kind == ActionKind.JUDGMENT and action.condition is not None:
        if not condition.evaluate(action.condition, ctx):
            reason = f"judgment condition {action.condition!r} false, step not invoked"
            return Decision(Outcome.SKIP, reason=reason, decided_by="condition",
                            audit=_audit(Outcome.SKIP, "condition", reason))

    # 4. Resource confinement. Render the inputs, compute what this dispatch
    # will act on, and require a grant to admit each target. The checked
    # target replaces the raw input, so the impl receives what was authorized.
    inputs = _render_inputs(action.inputs, ctx)
    try:
        demands = permissions.demands_for(action.impl, inputs)
    except permissions.ResourceError as e:
        return _deny("resource", f"action {action.id!r}: {e}")
    outside = permissions.unadmitted(demands, grants)
    if outside:
        return _deny("resource", (
            f"action {action.id!r} impl {action.impl!r} would act on "
            f"{[f'{d.requirement} on {d.target}' for d in outside]}, outside "
            f"the worker's grants {granted_sorted}"
        ))
    for d in demands:
        if d.input is not None:
            inputs[d.input] = d.target

    # 5. ALLOW, and only now is the implementation resolved. A resolution failure
    # is a mechanism failure (broken impl), not a denial: still no callable.
    if action.impl.startswith("worker:"):
        return _authorize_call(action, inputs, granted, grants, _audit, _deny)
    try:
        fn = _resolve_impl(action.impl)
    except Exception as e:
        return Decision(Outcome.ALLOW, decided_by="ok", fn=None,
                        resolution_error=f"impl resolution failed: {e}",
                        audit=_audit(Outcome.ALLOW, "ok", "allowed; resolution failed"),
                        inputs=inputs)
    return Decision(Outcome.ALLOW, decided_by="ok", fn=fn,
                    audit=_audit(Outcome.ALLOW, "ok", "allowed"), inputs=inputs)


def _authorize_call(action: Action, inputs: dict, granted, grants: list[str],
                    _audit, _deny) -> Decision:
    """Delegation: authorize `impl: worker:<name>` and build the called
    worker's token.

    The called worker runs under an attenuated token and nothing else. Its
    grants are the meet of what the caller delegates and what the called
    worker's own manifest declares, so it holds no more than either. The
    manifest's `delegate:` list is literal, so the caller's run time data
    cannot change what is handed over.
    """
    from . import registry  # local: registry pulls in the manifest parser

    name = action.impl[len("worker:"):]
    delegated = list(action.delegate or [])

    def _broken(msg: str) -> Decision:
        return Decision(Outcome.ALLOW, decided_by="ok", fn=None,
                        resolution_error=f"impl resolution failed: {msg}",
                        audit=_audit(Outcome.ALLOW, "ok", "allowed; resolution failed"),
                        inputs=inputs)

    wide = [d for d in delegated
            if not any(permissions.narrows(d, g) for g in grants)]
    if wide:
        return _deny("delegation", (
            f"action {action.id!r} delegates {wide} to worker {name!r}, not "
            f"within the caller's grants {sorted(set(grants))}"
        ))

    try:
        callee = registry.load(name)
    except Exception as e:
        return _broken(f"worker {name!r}: {e}")

    unknown = sorted(set(inputs) - set(callee.config))
    if unknown:
        return _broken(
            f"worker {name!r} has no config keys {unknown}; a call's inputs "
            f"override the called worker's declared config and nothing else"
        )

    effective = capability.meet(delegated, callee.permissions)
    try:
        parent = (granted if isinstance(granted, capability.Capability)
                  else capability.mint("(direct)", grants))
        child = capability.attenuate(parent, name, effective)
    except capability.CapabilityError as e:
        return _deny("delegation", f"action {action.id!r}: {e}")

    # Refuse the whole call now if the called worker would be denied later,
    # so a call never runs half of a worker.
    short: dict[str, list[str]] = {}
    for a in callee.actions:
        m = permissions.missing_permissions(a.impl, list(effective))
        if m:
            short[a.id] = sorted(m)
    if short:
        return _deny("delegation", (
            f"action {action.id!r} delegates {delegated} to worker {name!r}, "
            f"which needs more for {short}"
        ))

    audit = _audit(Outcome.ALLOW, "ok", "allowed")
    audit["delegated"] = {"to": name, "grants": list(effective)}
    return Decision(Outcome.ALLOW, decided_by="ok", fn=None, audit=audit,
                    inputs=inputs, call=Call(callee, child))


def _resolve_impl(impl: str) -> Callable:
    """`builtin:<module>.<fn>` to callable. Private to the monitor: the executor
    has no other route to a builtin. `file:` scheme is deferred to v0.2."""
    if impl.startswith("builtin:"):
        path = impl[len("builtin:"):]
        if "." not in path:
            raise ImplError(f"builtin impl must be `module.fn`, got {impl!r}")
        module_path, fn_name = path.rsplit(".", 1)
        mod = importlib.import_module(f"nia.workers._builtins.{module_path}")
        if not hasattr(mod, fn_name):
            raise ImplError(f"builtin {impl!r}: function {fn_name!r} not found")
        return getattr(mod, fn_name)
    if impl.startswith("file:"):
        raise ImplError("file: impls not supported in v0.1 (coming v0.2)")
    raise ImplError(f"unknown impl scheme: {impl!r}")


def _render_inputs(inputs: dict, ctx: dict) -> dict:
    """Minimal templating: `{{ config.x }}` and `{{ actions.id.results.y }}`.
    Private to the monitor so the inputs an impl receives are the inputs the
    decision was made on."""
    rendered: dict[str, Any] = {}
    for k, v in inputs.items():
        rendered[k] = _render_value(v, ctx)
    return rendered


def _render_value(v: Any, ctx: dict) -> Any:
    if isinstance(v, str) and v.startswith("{{") and v.endswith("}}"):
        expr = v[2:-2].strip()
        return condition.access(expr, ctx)
    if isinstance(v, list):
        return [_render_value(x, ctx) for x in v]
    if isinstance(v, dict):
        return {k: _render_value(x, ctx) for k, x in v.items()}
    return v
