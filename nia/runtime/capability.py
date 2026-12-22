"""Capability tokens: the object behind a worker's grants.

A worker's authority used to be a plain list of permission strings. It is now
a `Capability`: a chain of links, each naming a holder and the grants that
holder has, sealed with an HMAC chain in the style of macaroons.

  - `mint(holder, grants)` makes a root token. The executor mints one per run
    from the worker's manifest. Minting needs the runtime key.
  - `attenuate(cap, holder, grants)` derives a child token for another holder.
    Every child grant must narrow a grant of the parent
    (`permissions.narrows`). There is no operation that widens.
  - `verify(cap)` checks the seal and checks again that every link narrows the
    link before it, then returns the grants of the last link. The reference
    monitor calls this on every dispatch, so a delegation bug that handed over
    too much is caught at the chokepoint instead of being trusted.

The seal: link 0 is signed with the runtime key, and link i is signed with the
signature of link i-1. A holder can therefore attenuate without the runtime
key, and nobody can build or extend a chain from data alone.

Trust boundary, stated plainly. The runtime key is random per process and never
written anywhere, so a token is valid only inside the process that minted it.
What the seal protects against is data: manifest text, action inputs, model
output, and persisted run files cannot be turned into a valid token. It does
not protect against Python code running in the same process, which could call
`mint` directly. That is the same boundary the monitor already documents.
Tokens that survive a process, or travel between machines, would need a
persisted key or public key signatures (see docs/capabilities.md).

A token's signature is a bearer secret. `describe()` gives the chain without
it, and that is the only form that goes into audit records.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, field

from . import permissions

_KEY = secrets.token_bytes(32)

# Longest allowed chain: one root plus this many delegations.
MAX_DELEGATIONS = 4


class CapabilityError(ValueError):
    """A token failed verification."""


class AttenuationError(CapabilityError):
    """A derived token asked for more than its parent holds."""


@dataclass(frozen=True)
class Link:
    holder: str
    grants: tuple[str, ...]


@dataclass(frozen=True)
class Capability:
    links: tuple[Link, ...]
    sig: bytes = field(repr=False, compare=False)

    @property
    def holder(self) -> str:
        return self.links[-1].holder

    @property
    def grants(self) -> tuple[str, ...]:
        return self.links[-1].grants

    @property
    def holders(self) -> tuple[str, ...]:
        return tuple(link.holder for link in self.links)

    def describe(self) -> list[dict]:
        """The chain without the signature, safe to persist."""
        return [{"holder": link.holder, "grants": list(link.grants)}
                for link in self.links]


def _seal(key: bytes, link: Link) -> bytes:
    msg = json.dumps([link.holder, list(link.grants)],
                     separators=(",", ":")).encode()
    return hmac.new(key, msg, hashlib.sha256).digest()


def _link(holder: str, grants) -> Link:
    if not isinstance(holder, str) or not holder:
        raise CapabilityError(f"holder must be a non-empty string, got {holder!r}")
    out: list[str] = []
    for g in grants:
        try:
            permissions.parse(g)
        except permissions.PermissionSyntaxError as e:
            raise CapabilityError(str(e)) from e
        if g not in out:
            out.append(g)
    return Link(holder, tuple(out))


def mint(holder: str, grants) -> Capability:
    """Make a root token. Only the runtime key can produce its seal."""
    link = _link(holder, grants)
    return Capability((link,), _seal(_KEY, link))


def _unnarrowed(child: tuple[str, ...], parent: tuple[str, ...]) -> list[str]:
    return [g for g in child if not any(permissions.narrows(g, p) for p in parent)]


def attenuate(cap: Capability, holder: str, grants) -> Capability:
    """Derive a token for `holder` carrying `grants`, each of which must narrow
    a grant of `cap`. Raises AttenuationError otherwise."""
    link = _link(holder, grants)
    if len(cap.links) > MAX_DELEGATIONS:
        raise AttenuationError(
            f"delegation chain is already {len(cap.links) - 1} deep "
            f"(limit {MAX_DELEGATIONS})"
        )
    if holder in cap.holders:
        raise AttenuationError(
            f"delegation cycle: {holder!r} is already in the chain "
            f"{list(cap.holders)}"
        )
    wide = _unnarrowed(link.grants, cap.grants)
    if wide:
        raise AttenuationError(
            f"{cap.holder!r} cannot delegate {wide} to {holder!r}: not within "
            f"its own grants {list(cap.grants)}"
        )
    return Capability(cap.links + (link,), _seal(cap.sig, link))


def verify(cap: Capability) -> tuple[str, ...]:
    """Check the seal and the attenuation of every link. Returns the effective
    grants (those of the last link). Raises CapabilityError on any failure."""
    if not isinstance(cap, Capability) or not cap.links:
        raise CapabilityError("not a capability token")
    if len(cap.links) > MAX_DELEGATIONS + 1:
        raise CapabilityError("delegation chain too long")
    key = _KEY
    for link in cap.links:
        key = _seal(key, link)
    if not isinstance(cap.sig, bytes) or not hmac.compare_digest(key, cap.sig):
        raise CapabilityError("bad seal: token was not issued by this runtime")
    for parent, child in zip(cap.links, cap.links[1:]):
        wide = _unnarrowed(child.grants, parent.grants)
        if wide:
            raise CapabilityError(
                f"link for {child.holder!r} holds {wide}, not within the "
                f"grants of {parent.holder!r}"
            )
    if len(set(cap.holders)) != len(cap.holders):
        raise CapabilityError("delegation cycle in chain")
    return cap.grants


def meet(a, b) -> tuple[str, ...]:
    """Grants authorized by both lists: each result narrows a grant of `a` and
    a grant of `b`. Used so a called worker holds no more than what was
    delegated and no more than its own manifest declares."""
    out: list[str] = []
    for x in a:
        if any(permissions.narrows(x, y) for y in b) and x not in out:
            out.append(x)
    for y in b:
        if any(permissions.narrows(y, x) for x in a) and y not in out:
            out.append(y)
    return tuple(out)
