"""Worker manifest parser.

Strict by design. Anything that ships with `nia worker install` must pass
through this parser cleanly. Once v0.1 lands publicly, breaking changes
require a schema_version bump.

The runtime invariant this parser enforces:
  A judgment action MUST have a non-empty `condition`.
  No exceptions. This is the architectural thesis encoded in the loader.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from . import permissions as _perms
from .types import (
    SCHEMA_VERSION,
    Action,
    ActionKind,
    Output,
    RetryBackoff,
    RetryPolicy,
    Trigger,
    WorkerManifest,
)


class ManifestError(ValueError):
    """Raised when a worker.yaml is malformed or violates a runtime invariant."""


# Top-level keys allowed on a worker manifest. Unknown keys are rejected
# rather than silently ignored — this keeps the protocol surface explicit.
_TOP_LEVEL_KEYS = {
    "name", "version", "schema_version", "description", "author",
    "homepage", "license", "tags", "trigger", "permissions", "config",
    "actions", "outputs",
}

_ACTION_KEYS = {
    "id", "kind", "impl", "inputs", "when", "timeout", "retry",
    "condition", "cost_ceiling_usd", "delegate",
}

_TRIGGER_KEYS = {"cron", "interval", "manual", "event"}


def load(path: Path) -> WorkerManifest:
    """Load and validate a worker.yaml file."""
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict):
        raise ManifestError(f"{path}: top-level must be a mapping")

    unknown = set(raw) - _TOP_LEVEL_KEYS
    if unknown:
        raise ManifestError(f"{path}: unknown top-level keys: {sorted(unknown)}")

    name = _require_str(raw, "name", path)
    if not _is_kebab(name):
        raise ManifestError(f"{path}: name must be kebab-case, got {name!r}")
    version = _require_str(raw, "version", path)
    schema_version = raw.get("schema_version", SCHEMA_VERSION)
    if str(schema_version) != SCHEMA_VERSION:
        raise ManifestError(
            f"{path}: schema_version {schema_version!r} not supported "
            f"by runtime (expected {SCHEMA_VERSION!r})"
        )

    trigger = _parse_trigger(raw.get("trigger"), path)
    actions = _parse_actions(raw.get("actions"), path)
    outputs = _parse_outputs(raw.get("outputs", []), path)
    granted = list(raw.get("permissions") or [])
    for g in granted:
        try:
            _perms.parse(g)
        except _perms.PermissionSyntaxError as e:
            raise ManifestError(f"{path}: permissions: {e}")

    # Permission enforcement at load time. Every action's impl must have its
    # declared requirements covered by the worker's `permissions:` block.
    # The bundled actions register their requirements in
    # nia/runtime/permissions.py. Decorative permissions blocks are rejected
    # here, and so is a builtin that never registered its requirements.
    for action in actions:
        missing = _perms.missing_permissions(action.impl, granted)
        unregistered = sorted(m for m in missing if m.startswith("unregistered:"))
        if unregistered:
            raise ManifestError(
                f"{path}: action {action.id!r} uses impl {action.impl!r}, which "
                f"has no entry in BUILTIN_REQUIREMENTS "
                f"(nia/runtime/permissions.py). Register what it needs, with "
                f"an empty set if it needs nothing."
            )
        if missing:
            raise ManifestError(
                f"{path}: action {action.id!r} uses impl {action.impl!r} which "
                f"requires permissions {sorted(missing)} not declared in the "
                f"worker's `permissions:` block. Add them, or change the impl."
            )
        # Fixed targets (a builtin's hardcoded host, the name of a called
        # worker) are known now, so a grant scoped to a different resource is
        # rejected at load instead of at the first run.
        fixed = [d for d in _perms.demands_for(action.impl, {}) if d.input is None]
        outside = _perms.unadmitted(fixed, granted)
        if outside:
            raise ManifestError(
                f"{path}: action {action.id!r} uses impl {action.impl!r}, which "
                f"acts on {[f'{d.requirement} on {d.target}' for d in outside]}. "
                f"No entry in the worker's `permissions:` block admits that."
            )
        # Delegation can only narrow. A worker cannot hand a called worker
        # anything it was not itself granted.
        if action.impl.startswith("worker:"):
            if action.impl[len("worker:"):] == name:
                raise ManifestError(
                    f"{path}: action {action.id!r} calls its own worker"
                )
            for d in action.delegate or []:
                if not any(_perms.narrows(d, g) for g in granted):
                    raise ManifestError(
                        f"{path}: action {action.id!r} delegates {d!r}, which "
                        f"is not within this worker's own `permissions:` "
                        f"{granted}. A worker can only delegate what it holds."
                    )

    return WorkerManifest(
        name=name,
        version=version,
        schema_version=str(schema_version),
        description=str(raw.get("description", "")),
        author=str(raw.get("author", "")),
        homepage=str(raw.get("homepage", "")),
        license=str(raw.get("license", "")),
        tags=list(raw.get("tags") or []),
        trigger=trigger,
        permissions=granted,
        config=dict(raw.get("config") or {}),
        actions=actions,
        outputs=outputs,
        source_path=path,
    )


def _parse_trigger(raw: Any, path: Path) -> Trigger:
    if not isinstance(raw, dict):
        raise ManifestError(f"{path}: `trigger` is required and must be a mapping")
    unknown = set(raw) - _TRIGGER_KEYS
    if unknown:
        raise ManifestError(f"{path}: trigger has unknown keys: {sorted(unknown)}")
    set_keys = [k for k in _TRIGGER_KEYS if raw.get(k) not in (None, False)]
    if len(set_keys) != 1:
        raise ManifestError(
            f"{path}: trigger must set exactly one of "
            f"{sorted(_TRIGGER_KEYS)} (found {set_keys})"
        )
    t = Trigger()
    if "cron" in raw and raw["cron"]:
        t.cron = str(raw["cron"])
    if "interval" in raw and raw["interval"]:
        iv = raw["interval"]
        if not isinstance(iv, dict):
            raise ManifestError(f"{path}: trigger.interval must be a mapping")
        total = 0
        total += int(iv.get("seconds", 0))
        total += int(iv.get("minutes", 0)) * 60
        total += int(iv.get("hours", 0)) * 3600
        total += int(iv.get("days", 0)) * 86400
        if total <= 0:
            raise ManifestError(f"{path}: trigger.interval must be > 0")
        t.interval_seconds = total
    if raw.get("manual"):
        t.manual = True
    if raw.get("event"):
        t.event = dict(raw["event"])
    return t


def _parse_actions(raw: Any, path: Path) -> list[Action]:
    if not isinstance(raw, list) or not raw:
        raise ManifestError(f"{path}: `actions` is required and must be a non-empty list")
    seen: set[str] = set()
    out: list[Action] = []
    for i, a in enumerate(raw):
        if not isinstance(a, dict):
            raise ManifestError(f"{path}: actions[{i}] must be a mapping")
        unknown = set(a) - _ACTION_KEYS
        if unknown:
            raise ManifestError(f"{path}: actions[{i}] has unknown keys: {sorted(unknown)}")
        aid = _require_str(a, "id", path)
        if aid in seen:
            raise ManifestError(f"{path}: duplicate action id {aid!r}")
        seen.add(aid)
        try:
            kind = ActionKind(a.get("kind", "deterministic"))
        except ValueError:
            raise ManifestError(
                f"{path}: actions[{aid}].kind must be one of "
                f"{[k.value for k in ActionKind]}"
            )
        impl = _require_str(a, "impl", path)
        if not impl.startswith(("builtin:", "file:", "worker:")):
            raise ManifestError(
                f"{path}: actions[{aid}].impl must start with `builtin:`, "
                f"`file:` or `worker:`"
            )
        delegate = _parse_delegate(a, aid, impl, path)

        # The runtime invariant: judgment requires a condition.
        condition = a.get("condition")
        if kind == ActionKind.JUDGMENT and not condition:
            raise ManifestError(
                f"{path}: actions[{aid}] kind=judgment requires a `condition` "
                f"(this is the runtime's cost-guard contract)"
            )
        if impl.startswith("worker:") and kind != ActionKind.DETERMINISTIC:
            raise ManifestError(
                f"{path}: actions[{aid}] calls a worker and must be "
                f"kind=deterministic (the called worker gates its own "
                f"judgment steps)"
            )

        retry = RetryPolicy()
        if "retry" in a and a["retry"]:
            rraw = a["retry"]
            if not isinstance(rraw, dict):
                raise ManifestError(f"{path}: actions[{aid}].retry must be a mapping")
            retry.attempts = int(rraw.get("attempts", 1))
            if "backoff" in rraw:
                try:
                    retry.backoff = RetryBackoff(rraw["backoff"])
                except ValueError:
                    raise ManifestError(
                        f"{path}: actions[{aid}].retry.backoff must be one of "
                        f"{[b.value for b in RetryBackoff]}"
                    )

        out.append(Action(
            id=aid,
            kind=kind,
            impl=impl,
            inputs=dict(a.get("inputs") or {}),
            when=str(a.get("when", "true")),
            timeout=int(a.get("timeout", 30)),
            retry=retry,
            condition=str(condition) if condition else None,
            cost_ceiling_usd=(
                float(a["cost_ceiling_usd"]) if "cost_ceiling_usd" in a else None
            ),
            delegate=delegate,
        ))
    return out


def _parse_delegate(a: dict, aid: str, impl: str, path: Path) -> list[str] | None:
    """`delegate:` is required on a `worker:` action and forbidden elsewhere.

    It is a literal list of permission strings. No templating: what one worker
    hands another is fixed by the manifest, so nothing computed at run time
    (a model's output included) can change it.
    """
    if not impl.startswith("worker:"):
        if "delegate" in a:
            raise ManifestError(
                f"{path}: actions[{aid}].delegate is only valid with "
                f"`impl: worker:<name>`"
            )
        return None
    target = impl[len("worker:"):]
    if not _is_kebab(target):
        raise ManifestError(
            f"{path}: actions[{aid}].impl must name a worker in kebab-case, "
            f"got {impl!r}"
        )
    raw = a.get("delegate")
    if not isinstance(raw, list):
        raise ManifestError(
            f"{path}: actions[{aid}] calls a worker and must declare "
            f"`delegate:` as a list (empty if the called worker needs nothing)"
        )
    for d in raw:
        try:
            _perms.parse(d)
        except _perms.PermissionSyntaxError as e:
            raise ManifestError(f"{path}: actions[{aid}].delegate: {e}")
    return list(raw)


def _parse_outputs(raw: Any, path: Path) -> list[Output]:
    if not isinstance(raw, list):
        raise ManifestError(f"{path}: outputs must be a list")
    out: list[Output] = []
    for i, o in enumerate(raw):
        if not isinstance(o, dict):
            raise ManifestError(f"{path}: outputs[{i}] must be a mapping")
        out.append(Output(
            id=_require_str(o, "id", path),
            description=str(o.get("description", "")),
            path=o.get("path"),
            counter=o.get("counter"),
        ))
    return out


def _require_str(d: dict, key: str, path: Path) -> str:
    v = d.get(key)
    if not isinstance(v, str) or not v:
        raise ManifestError(f"{path}: required field `{key}` missing or not a string")
    return v


def _is_kebab(s: str) -> bool:
    return bool(s) and all(c.islower() or c.isdigit() or c == "-" for c in s) and not s.startswith("-")
