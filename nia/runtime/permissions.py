"""Permissions: what a worker is granted, what an action needs, and whether a
concrete dispatch stays inside the grant.

A permission is a string `<service>:<scope>[:<resource>]`, for example
`imap:read` or `filesystem:write:~/.nia/briefs`.

Two checks are built on it. Both run at manifest load time where they can, and
again at dispatch time in the reference monitor.

1. Category (`covers`, `missing_permissions`). Every action's impl has a set of
   declared requirements in `BUILTIN_REQUIREMENTS`. The worker's `permissions:`
   block must cover each one. A grant `g` covers a requirement `r` iff `g == r`
   or `g.startswith(r + ":")`, so `filesystem:write:~/.nia/briefs` covers
   `filesystem:write` and `imap` does not cover `imap:read`. A builtin that is
   not registered is refused, not assumed harmless.

2. Resource confinement (`demands_for`, `admits`, `unadmitted`). A builtin that
   acts on a resource named by one of its inputs declares that in
   `BUILTIN_RESOURCES`. At dispatch the monitor reads the rendered input, turns
   it into a concrete demand such as `filesystem:write` on
   `/Users/me/.nia/briefs`, and requires some grant to admit it. A grant with no
   resource part admits any target. A grant with a resource part admits only
   targets inside that resource. The monitor then hands the builtin the exact
   target it checked.

`narrows` is the attenuation order on grants: `narrows(child, parent)` holds
when `child` authorizes no more than `parent`. Delegation (see capability.py)
may only move down this order.

What this still does not do: it does not watch what a builtin does after it is
invoked. A builtin is trusted to act on the target it was handed. Confinement at
the syscall layer needs real sandboxing, which is Phase II research.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, NamedTuple


class PermissionSyntaxError(ValueError):
    """A permission string is not `<service>:<scope>[:<resource>]`."""


class ResourceError(ValueError):
    """A resource bound input did not render to a usable target."""


# What each bundled builtin needs in the worker's `permissions:` block. Every
# builtin must appear here, with an explicit empty set if it needs nothing. An
# unregistered builtin is refused at load time and denied at dispatch.
BUILTIN_REQUIREMENTS: dict[str, set[str]] = {
    # email
    "email.sweep_recent": {"imap:read"},
    "email.send": {"smtp:send"},
    # notion
    "notion.due_reminders": {"notion:read"},
    "notion.email_sync": {"notion:write", "imap:read"},
    "notion.git_sync": {"notion:write", "filesystem:read"},
    "notion.stripe_sync": {"notion:write", "stripe:read"},
    # claude (judgment)
    "claude.classify": {"llm:claude"},
    # imessage
    "imessage.send_pdf": {"imessage:send"},
    # render
    "render.morning_brief_pdf": {"filesystem:write"},
    # govcon
    "govcon.scan_solicitations": {"net:fetch", "filesystem:write"},
    "govcon.format_digest": set(),
    # sensor (deterministic, cheap) and vision (judgment, camera gated)
    "sensor.motion_event": {"sensor:read"},
    "vision.describe_frame": {"camera:read"},
    # debug
    "debug.echo": set(),
    "debug.counter": set(),
}

# Calling another worker (`impl: worker:<name>`) needs this, scoped by name.
WORKER_INVOKE = "worker:invoke"

# A service name no manifest may grant. It marks requirements that can never
# be covered.
RESERVED_SERVICES = frozenset({"unregistered"})


@dataclass(frozen=True)
class ResourceBinding:
    """Ties one requirement of a builtin to the resource it acts on.

    `input` names the builtin input that carries the target. `default` is the
    target when that input is absent. With `input=None` the target is the
    constant `default` (a builtin with a fixed endpoint).
    """
    requirement: str
    input: str | None = None
    default: str | None = None


# Which builtins act on a resource named by their inputs. A builtin listed in
# BUILTIN_REQUIREMENTS but not here is checked by category only: a resource
# part on its grant is a label the runtime does not yet enforce.
BUILTIN_RESOURCES: dict[str, tuple[ResourceBinding, ...]] = {
    "render.morning_brief_pdf": (
        ResourceBinding("filesystem:write", input="output_dir",
                        default="~/.nia/briefs"),
    ),
    "govcon.scan_solicitations": (
        ResourceBinding("filesystem:write", input="state_file",
                        default="~/.nia/govcon_seen.json"),
        ResourceBinding("net:fetch", default="api.www.sbir.gov"),
    ),
}


# ─── grammar ─────────────────────────────────────────────────────────────


class Perm(NamedTuple):
    service: str
    scope: str
    resource: str | None


_NAME = re.compile(r"^[a-z][a-z0-9_-]*$")


def parse(s: str) -> Perm:
    """Parse `<service>:<scope>[:<resource>]`. The resource may contain `:`."""
    if not isinstance(s, str):
        raise PermissionSyntaxError(f"permission must be a string, got {s!r}")
    parts = s.split(":", 2)
    if len(parts) < 2:
        raise PermissionSyntaxError(
            f"permission {s!r} must be <service>:<scope>[:<resource>]"
        )
    service, scope = parts[0], parts[1]
    if not _NAME.match(service) or not _NAME.match(scope):
        raise PermissionSyntaxError(
            f"permission {s!r}: service and scope must be lowercase names"
        )
    if service in RESERVED_SERVICES:
        raise PermissionSyntaxError(f"permission {s!r}: service {service!r} is reserved")
    resource = parts[2] if len(parts) == 3 else None
    if resource is not None and (not resource or "{{" in resource):
        raise PermissionSyntaxError(
            f"permission {s!r}: resource must be a non-empty literal"
        )
    return Perm(service, scope, resource)


# ─── category ────────────────────────────────────────────────────────────


def required_for_impl(impl: str) -> set[str]:
    """Return the permissions required by an action's `impl`.

    `builtin:<module>.<fn>` is looked up in BUILTIN_REQUIREMENTS. An
    unregistered builtin gets a requirement under a reserved service, which no
    manifest can grant, so it is refused everywhere the category check runs.
    `worker:<name>` requires WORKER_INVOKE. `file:` impls are not supported by
    the runtime yet and have no static requirements.
    """
    if impl.startswith("worker:"):
        return {WORKER_INVOKE}
    if not impl.startswith("builtin:"):
        return set()
    key = impl[len("builtin:"):]
    if key not in BUILTIN_REQUIREMENTS:
        return {f"unregistered:builtin:{key}"}
    return BUILTIN_REQUIREMENTS[key]


def covers(grant: str, requirement: str) -> bool:
    """True iff `grant` covers `requirement`.

    Equality matches. A more specific grant (with an extra `:resource`) also
    matches. The reverse does not: a grant of `imap` does not cover
    `imap:read` (the grant is too vague).
    """
    if grant == requirement:
        return True
    return grant.startswith(requirement + ":")


def missing_permissions(impl: str, granted: list[str]) -> set[str]:
    """Return the requirements for `impl` that are not covered by `granted`.

    Empty set means the worker has declared everything the impl needs.
    """
    required = required_for_impl(impl)
    granted_set = set(granted)
    missing: set[str] = set()
    for req in required:
        if any(covers(g, req) for g in granted_set):
            continue
        missing.add(req)
    return missing


# ─── resources ───────────────────────────────────────────────────────────


def _kind(service: str, resource: str) -> str:
    """How a resource of this service is compared: path, host, or label."""
    if service == "filesystem" and resource[:1] in ("/", "~"):
        return "path"
    if service == "net":
        return "host"
    return "label"


def canonical(service: str, resource: str) -> str:
    """Normal form of a resource, used for comparison and handed to builtins.

    Paths are expanded and resolved through symlinks, so a link inside a
    granted directory that points outside it does not pass. Hosts are
    lowercased. Labels are opaque.
    """
    kind = _kind(service, resource)
    if kind == "path":
        return os.path.realpath(os.path.expanduser(resource))
    if kind == "host":
        return resource.strip().lower().rstrip(".")
    return resource


def _within(service: str, child: str, parent: str) -> bool:
    """True iff resource `child` lies inside resource `parent`."""
    kind = _kind(service, parent)
    if _kind(service, child) != kind:
        return False
    c, p = canonical(service, child), canonical(service, parent)
    if c == p:
        return True
    if kind == "path":
        return c.startswith(p.rstrip(os.sep) + os.sep)
    if kind == "host":
        return c.endswith("." + p)
    return False


def narrows(child: str, parent: str) -> bool:
    """The attenuation order: `child` authorizes no more than `parent`.

    Same service and scope, and the child's resource lies inside the parent's.
    A parent with no resource is the widest grant of its service and scope. A
    child with no resource narrows only a parent with no resource. Malformed
    strings narrow nothing.
    """
    try:
        c, p = parse(child), parse(parent)
    except PermissionSyntaxError:
        return False
    if (c.service, c.scope) != (p.service, p.scope):
        return False
    if p.resource is None:
        return True
    if c.resource is None:
        return False
    return _within(c.service, c.resource, p.resource)


class Demand(NamedTuple):
    """A concrete request made by one dispatch: `requirement` on `target`."""
    requirement: str
    target: str
    input: str | None


def bindings_for_impl(impl: str) -> tuple[ResourceBinding, ...]:
    if impl.startswith("worker:"):
        return (ResourceBinding(WORKER_INVOKE, default=impl[len("worker:"):]),)
    if impl.startswith("builtin:"):
        return BUILTIN_RESOURCES.get(impl[len("builtin:"):], ())
    return ()


def demands_for(impl: str, inputs: dict[str, Any]) -> list[Demand]:
    """The concrete demands of dispatching `impl` with these rendered inputs.

    Raises ResourceError when a bound input is present but is not a string;
    the monitor treats that as a denial.
    """
    out: list[Demand] = []
    for b in bindings_for_impl(impl):
        raw = inputs.get(b.input) if b.input is not None else None
        if raw is None or raw == "":
            raw = b.default
        if not isinstance(raw, str) or not raw:
            raise ResourceError(
                f"input {b.input!r} must be a string naming the target of "
                f"{b.requirement}, got {raw!r}"
            )
        service = parse(b.requirement).service
        out.append(Demand(b.requirement, canonical(service, raw), b.input))
    return out


def admits(grant: str, demand: Demand) -> bool:
    """True iff `grant` authorizes `demand`: it covers the requirement and its
    resource part, if any, contains the target."""
    if not covers(grant, demand.requirement):
        return False
    try:
        g = parse(grant)
    except PermissionSyntaxError:
        return False
    if g.resource is None:
        return True
    return _within(g.service, demand.target, g.resource)


def unadmitted(demands: list[Demand], granted: list[str]) -> list[Demand]:
    """The demands no grant admits. Empty means the dispatch is confined."""
    return [d for d in demands if not any(admits(g, d) for g in granted)]
