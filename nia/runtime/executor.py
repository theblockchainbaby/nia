"""Worker execution engine.

The minimum viable executor for v0.1:
  - Load a manifest
  - Iterate actions in order
  - For each: ask the reference monitor to authorize the dispatch, and only on
    ALLOW invoke the resolved impl, capturing the result
  - Persist the Run to ~/.nia/runs/<worker>/<id>.json

Authorization is not done here. Every action passes through
`monitor.authorize_action`, which folds capability, the `when`/`condition`
gates, and resource confinement into one decision and is the only thing that
resolves an implementation or renders its inputs. The executor can invoke an
implementation only if the monitor returned ALLOW for that action, and only
with the inputs that decision was made on. See nia/runtime/monitor.py.

Authority is a capability token (nia/runtime/capability.py). A run started
from the outside mints a root token from the worker's manifest. A run started
by another worker (`impl: worker:<name>`) is handed an attenuated token by the
monitor and holds nothing else: its own manifest's grants are not consulted
as a source of authority.

What's intentionally NOT in v0.1:
  - Parallel actions (sequential only; deterministic order)
  - Retry policy (declared but not enforced yet)
  - Timeout enforcement (declared but advisory)
  - Cost ceiling enforcement (declared but advisory)

These ship in v0.2. The protocol surface (manifest fields) is locked NOW so
adding them later does not break existing manifests.
"""
from __future__ import annotations

import os
import traceback
from typing import Any

from . import capability, monitor, state
from .types import (
    Action,
    ActionResult,
    Run,
    RunStatus,
    WorkerManifest,
    utc_now,
)


def execute(manifest: WorkerManifest, *, dry_run: bool = False,
            trigger_source: str = "manual",
            token: capability.Capability | None = None,
            config_overrides: dict[str, Any] | None = None) -> Run:
    """Run a worker once. Returns the completed Run (also persisted to disk).

    `token` and `config_overrides` are set only when another worker calls this
    one: the token is the attenuated authority the monitor built for the call.
    """
    run = Run(
        id=state.new_run_id(),
        worker=manifest.name,
        worker_version=manifest.version,
        started_at=utc_now(),
        status=RunStatus.RUNNING,
        dry_run=dry_run,
        trigger_source=trigger_source,
    )
    state.save_run(run)

    # Context made available to `when` / `condition` expressions.
    # `env` exposes os.environ so manifests can reference secrets without
    # baking them into the YAML.
    ctx: dict[str, Any] = {
        "config": {**manifest.config, **(config_overrides or {})},
        "env": dict(os.environ),
        "actions": {},
    }

    try:
        if token is None:
            token = capability.mint(manifest.name, manifest.permissions)
        for action in manifest.actions:
            result = _run_action(action, ctx, dry_run=dry_run, granted=token,
                                 worker=manifest.name)
            run.actions.append(result)
            # Expose to subsequent `when` / `condition` evaluations.
            ctx["actions"][action.id] = {
                "results": dict(result.results),
                "status": result.status.value,
            }
            # Stop on first hard failure.
            if result.status == RunStatus.FAILED:
                run.status = RunStatus.FAILED
                run.error = result.error
                break
        else:
            run.status = RunStatus.SUCCESS
    except Exception as e:
        run.status = RunStatus.FAILED
        run.error = f"{type(e).__name__}: {e}"
    finally:
        run.finished_at = utc_now()
        state.save_run(run)

    return run


def _run_action(action: Action, ctx: dict, *, dry_run: bool,
                granted: capability.Capability, worker: str) -> ActionResult:
    started = utc_now()

    # Mandatory mediation: the executor obtains a callable only through the
    # monitor, and only on an ALLOW decision.
    decision = monitor.authorize_action(action, ctx, granted=granted)

    if decision.outcome is monitor.Outcome.DENY:
        # A denial is a containment event, distinct from a skip.
        return ActionResult(
            action_id=action.id,
            kind=action.kind,
            status=RunStatus.FAILED,
            started_at=started,
            finished_at=utc_now(),
            error=f"denied: {decision.reason}",
            audit=decision.audit,
        )

    if decision.outcome is monitor.Outcome.SKIP:
        # The manifest allowed this action; a gate said not now. Normal flow.
        return ActionResult(
            action_id=action.id,
            kind=action.kind,
            status=RunStatus.SKIPPED,
            started_at=started,
            finished_at=utc_now(),
            skipped_reason=decision.reason,
            audit=decision.audit,
        )

    # ALLOW of a call to another worker. The monitor built the called worker's
    # token; it runs under that and nothing else.
    if decision.call is not None:
        return _run_call(action, decision, started, dry_run=dry_run, worker=worker)

    # ALLOW. A missing callable means resolution failed (a broken impl), which
    # is an execution failure, not an authorization denial.
    if decision.fn is None:
        return ActionResult(
            action_id=action.id,
            kind=action.kind,
            status=RunStatus.FAILED,
            started_at=started,
            finished_at=utc_now(),
            error=decision.resolution_error or "impl resolution failed",
            audit=decision.audit,
        )

    # The inputs the monitor rendered and checked. The executor cannot render
    # inputs itself.
    inputs = decision.inputs if decision.inputs is not None else {}
    invocation_ctx = {
        "dry_run": dry_run,
        "worker_config": ctx["config"],
        "prior_actions": ctx["actions"],
    }

    try:
        result_obj = decision.fn(inputs=inputs, context=invocation_ctx)
        if not isinstance(result_obj, dict):
            result_obj = {"value": result_obj}
        return ActionResult(
            action_id=action.id,
            kind=action.kind,
            status=RunStatus.SUCCESS,
            started_at=started,
            finished_at=utc_now(),
            results=result_obj,
            audit=decision.audit,
        )
    except Exception as e:
        return ActionResult(
            action_id=action.id,
            kind=action.kind,
            status=RunStatus.FAILED,
            started_at=started,
            finished_at=utc_now(),
            error=f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=4)}",
            audit=decision.audit,
        )


def _run_call(action: Action, decision: monitor.Decision, started, *,
              dry_run: bool, worker: str) -> ActionResult:
    """Run the called worker under the attenuated token the monitor issued."""
    call = decision.call
    try:
        sub = execute(call.manifest, dry_run=dry_run,
                      trigger_source=f"worker:{worker}",
                      token=call.capability,
                      config_overrides=decision.inputs or {})
    except Exception as e:
        return ActionResult(
            action_id=action.id,
            kind=action.kind,
            status=RunStatus.FAILED,
            started_at=started,
            finished_at=utc_now(),
            error=f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=4)}",
            audit=decision.audit,
        )
    ok = sub.status == RunStatus.SUCCESS
    return ActionResult(
        action_id=action.id,
        kind=action.kind,
        status=RunStatus.SUCCESS if ok else RunStatus.FAILED,
        started_at=started,
        finished_at=utc_now(),
        results={
            "worker": sub.worker,
            "run_id": sub.id,
            "status": sub.status.value,
            "actions": {
                r.action_id: {"results": dict(r.results), "status": r.status.value,
                              "error": r.error}
                for r in sub.actions
            },
        },
        error=None if ok else f"called worker {sub.worker!r} failed: {sub.error}",
        audit=decision.audit,
    )
