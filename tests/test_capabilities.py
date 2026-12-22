"""Attenuation, resource confinement, capability tokens, and delegation.

Four properties, in the order the file tests them:

  1. Narrowing is real. `narrows` is an order on grants, and a grant's resource
     part confines what a dispatch may act on.
  2. Nothing is assumed harmless. Every builtin is registered, and an
     unregistered one is refused.
  3. Authority is a token. It cannot be built from data, and deriving one can
     only narrow.
  4. Delegation cannot amplify. A called worker holds no more than its caller
     delegated and no more than its own manifest declares, and nothing a run
     computes can change what is handed over.
"""
from __future__ import annotations

import dataclasses
import inspect
import itertools
import os
import pkgutil
from pathlib import Path

import pytest
import yaml

from nia.runtime import capability, executor, monitor, registry
from nia.runtime import permissions as perms
from nia.runtime.manifest import ManifestError, load
from nia.runtime.types import Action, ActionKind, RunStatus
from nia.workers import _builtins
from nia.workers._builtins import email as email_builtin
from nia.workers._builtins import render


def _ctx(config: dict | None = None, actions: dict | None = None) -> dict:
    return {"config": config or {}, "env": {}, "actions": actions or {}}


def _render_action(**inputs) -> Action:
    return Action(id="render", kind=ActionKind.DETERMINISTIC,
                  impl="builtin:render.morning_brief_pdf", inputs=inputs)


# ─── 1a. grammar and the narrowing order ─────────────────────────────────


def test_parse_splits_service_scope_resource():
    assert perms.parse("imap:read") == ("imap", "read", None)
    assert perms.parse("filesystem:write:~/.nia/briefs") == (
        "filesystem", "write", "~/.nia/briefs")
    # The resource may itself contain a colon.
    assert perms.parse("net:fetch:example.com:8443").resource == "example.com:8443"


@pytest.mark.parametrize("bad", [
    "imap", "", ":read", "imap:", "IMAP:read", "imap:read:", "imap read:x",
    "filesystem:write:{{ config.dir }}", 7, None,
])
def test_parse_rejects_malformed(bad):
    with pytest.raises(perms.PermissionSyntaxError):
        perms.parse(bad)


def test_narrows_same_and_scoped_under_unscoped():
    assert perms.narrows("imap:read", "imap:read")
    assert perms.narrows("filesystem:write:/data/briefs", "filesystem:write")


def test_unscoped_does_not_narrow_scoped():
    """Dropping the resource part widens. That is never an attenuation."""
    assert not perms.narrows("filesystem:write", "filesystem:write:/data/briefs")


def test_narrows_requires_same_service_and_scope():
    assert not perms.narrows("filesystem:read:/data", "filesystem:write:/data")
    assert not perms.narrows("notion:write", "imap:write")


def test_path_narrowing_is_by_directory_not_by_string_prefix():
    assert perms.narrows("filesystem:write:/data/briefs/2026",
                         "filesystem:write:/data/briefs")
    # A sibling whose name merely starts with the granted name is outside.
    assert not perms.narrows("filesystem:write:/data/briefs-evil",
                             "filesystem:write:/data/briefs")
    # Dot segments are resolved before comparing.
    assert not perms.narrows("filesystem:write:/data/briefs/../secrets",
                             "filesystem:write:/data/briefs")


def test_path_narrowing_follows_symlinks(tmp_path):
    granted = tmp_path / "briefs"
    outside = tmp_path / "outside"
    granted.mkdir()
    outside.mkdir()
    (granted / "link").symlink_to(outside)
    assert not perms.narrows(f"filesystem:write:{granted}/link",
                             f"filesystem:write:{granted}")


def test_host_narrowing_is_by_domain_label():
    assert perms.narrows("net:fetch:api.www.sbir.gov", "net:fetch:sbir.gov")
    assert perms.narrows("net:fetch:API.www.sbir.gov", "net:fetch:api.www.sbir.gov")
    assert not perms.narrows("net:fetch:evilsbir.gov", "net:fetch:sbir.gov")
    assert not perms.narrows("net:fetch:sbir.gov", "net:fetch:api.www.sbir.gov")


def test_label_resources_match_only_exactly():
    assert perms.narrows("worker:invoke:brief", "worker:invoke:brief")
    assert not perms.narrows("worker:invoke:brief-two", "worker:invoke:brief")
    # A filesystem resource that is not a path is a label, and admits no path.
    assert not perms.narrows("filesystem:read:/repos/nia",
                             "filesystem:read:any-git-repo")


_UNIVERSE = [
    "filesystem:write", "filesystem:write:/a", "filesystem:write:/a/b",
    "filesystem:write:/a/b/c", "filesystem:write:/ab", "filesystem:read:/a",
    "filesystem:write:some-label", "net:fetch", "net:fetch:gov",
    "net:fetch:sbir.gov", "net:fetch:api.sbir.gov", "imap:read",
    "worker:invoke", "worker:invoke:x",
]


def test_narrows_is_reflexive_and_transitive():
    """The formal model assumes `narrows` is a preorder. Checked here on a
    universe that mixes paths, hosts, labels, and unscoped grants."""
    for a in _UNIVERSE:
        assert perms.narrows(a, a)
    for a, b, c in itertools.product(_UNIVERSE, repeat=3):
        if perms.narrows(a, b) and perms.narrows(b, c):
            assert perms.narrows(a, c), (a, b, c)


def test_narrower_grant_never_admits_more():
    """The formal model assumes: if `g` narrows `g0` and `g` admits a demand,
    then `g0` admits it too. This is what makes delegation unable to amplify."""
    demands = [
        perms.Demand("filesystem:write", t, "x")
        for t in ("/a", "/a/b", "/a/b/c/d", "/ab", "/z")
    ] + [
        perms.Demand("net:fetch", h, None)
        for h in ("gov", "sbir.gov", "api.sbir.gov", "x.api.sbir.gov", "evil.com")
    ] + [perms.Demand("worker:invoke", n, None) for n in ("x", "y")]
    for g, g0 in itertools.product(_UNIVERSE, repeat=2):
        if not perms.narrows(g, g0):
            continue
        for d in demands:
            if perms.admits(g, d):
                assert perms.admits(g0, d), (g, g0, d)


def test_narrower_grant_never_covers_more():
    """The formal model assumes: if `g` narrows `g0` and `g` covers a
    requirement an action can actually have, then `g0` covers it too."""
    requirements = {perms.WORKER_INVOKE}
    for reqs in perms.BUILTIN_REQUIREMENTS.values():
        requirements |= reqs
    requirements |= {perms.parse(g).service + ":" + perms.parse(g).scope
                     for g in _UNIVERSE}
    for g, g0 in itertools.product(_UNIVERSE, repeat=2):
        if not perms.narrows(g, g0):
            continue
        for r in requirements:
            if perms.covers(g, r):
                assert perms.covers(g0, r), (g, g0, r)


# ─── 1b. resource confinement at the monitor ─────────────────────────────


def test_target_inside_grant_is_allowed_and_handed_over_canonical(tmp_path):
    briefs = tmp_path / "briefs"
    d = monitor.authorize_action(
        _render_action(output_dir=str(briefs / "sub" / ".." / "today")), _ctx(),
        granted=[f"filesystem:write:{briefs}"])
    assert d.outcome is monitor.Outcome.ALLOW
    # The impl receives the resolved target that was checked, not the raw input.
    assert d.inputs["output_dir"] == os.path.realpath(briefs / "today")
    assert d.audit["demands"] == [
        f"filesystem:write on {os.path.realpath(briefs / 'today')}"]


def test_target_outside_grant_is_denied_with_no_callable(tmp_path):
    d = monitor.authorize_action(
        _render_action(output_dir=str(tmp_path / "elsewhere")), _ctx(),
        granted=[f"filesystem:write:{tmp_path / 'briefs'}"])
    assert d.outcome is monitor.Outcome.DENY
    assert d.decided_by == "resource"
    assert d.fn is None and d.inputs is None
    assert "outside" in d.reason


def test_escape_through_dot_segments_is_denied(tmp_path):
    briefs = tmp_path / "briefs"
    d = monitor.authorize_action(
        _render_action(output_dir=f"{briefs}/../elsewhere"), _ctx(),
        granted=[f"filesystem:write:{briefs}"])
    assert d.outcome is monitor.Outcome.DENY
    assert d.decided_by == "resource"


def test_unscoped_grant_admits_any_target(tmp_path):
    d = monitor.authorize_action(
        _render_action(output_dir=str(tmp_path / "anywhere")), _ctx(),
        granted=["filesystem:write"])
    assert d.outcome is monitor.Outcome.ALLOW


def test_absent_input_is_checked_against_the_builtin_default():
    """No output_dir given: the target is the builtin's default, and a grant
    for some other directory does not admit it."""
    ok = monitor.authorize_action(
        _render_action(), _ctx(), granted=["filesystem:write:~/.nia/briefs"])
    assert ok.outcome is monitor.Outcome.ALLOW
    assert ok.inputs["output_dir"] == os.path.realpath(
        os.path.expanduser("~/.nia/briefs"))
    no = monitor.authorize_action(
        _render_action(), _ctx(), granted=["filesystem:write:/somewhere/else"])
    assert no.outcome is monitor.Outcome.DENY


def test_templated_target_is_rendered_then_checked(tmp_path):
    action = _render_action(output_dir="{{ config.output_dir }}")
    granted = [f"filesystem:write:{tmp_path / 'briefs'}"]
    inside = monitor.authorize_action(
        action, _ctx({"output_dir": str(tmp_path / "briefs")}), granted=granted)
    outside = monitor.authorize_action(
        action, _ctx({"output_dir": "/etc"}), granted=granted)
    assert inside.outcome is monitor.Outcome.ALLOW
    assert outside.outcome is monitor.Outcome.DENY


def test_target_that_is_not_a_string_is_denied(tmp_path):
    d = monitor.authorize_action(
        _render_action(output_dir=["/etc", str(tmp_path)]), _ctx(),
        granted=[f"filesystem:write:{tmp_path}"])
    assert d.outcome is monitor.Outcome.DENY
    assert d.decided_by == "resource"


def test_label_scoped_grant_admits_no_path(tmp_path):
    """A resource part the runtime cannot interpret as a path fails closed for
    a builtin whose target is a path."""
    d = monitor.authorize_action(
        _render_action(output_dir=str(tmp_path)), _ctx(),
        granted=["filesystem:write:wherever-i-like"])
    assert d.outcome is monitor.Outcome.DENY


def test_gate_is_decided_before_resource(tmp_path):
    """A gated action is a SKIP even if its inputs would be out of bounds."""
    action = _render_action(output_dir="/etc")
    action.when = "false"
    d = monitor.authorize_action(
        action, _ctx(), granted=[f"filesystem:write:{tmp_path}"])
    assert d.outcome is monitor.Outcome.SKIP


def _write_worker(root: Path, spec: dict) -> Path:
    d = root / spec["name"]
    d.mkdir(parents=True, exist_ok=True)
    p = d / "worker.yaml"
    p.write_text(yaml.safe_dump(spec))
    return p


def _worker(name: str, *, permissions=(), actions, config=None) -> dict:
    return {
        "name": name, "version": "0.1.0", "schema_version": "0.1",
        "trigger": {"manual": True}, "permissions": list(permissions),
        "config": config or {}, "actions": actions,
    }


def test_executor_never_invokes_a_builtin_outside_its_grant(tmp_path, monkeypatch):
    """End to end: the config points the brief at a directory the worker was
    not granted. The run fails as a denial and the builtin never runs."""
    def explode(**kwargs):
        raise AssertionError("builtin must not run outside its grant")
    monkeypatch.setattr(render, "morning_brief_pdf", explode)
    path = _write_worker(tmp_path, _worker(
        "brief", permissions=[f"filesystem:write:{tmp_path / 'briefs'}"],
        config={"output_dir": str(tmp_path / "not-briefs")},
        actions=[{"id": "render", "kind": "deterministic",
                  "impl": "builtin:render.morning_brief_pdf",
                  "inputs": {"output_dir": "{{ config.output_dir }}"}}]))
    run = executor.execute(load(path), dry_run=True)
    assert run.status == RunStatus.FAILED
    assert run.actions[0].error.startswith("denied:")
    assert run.actions[0].audit["decided_by"] == "resource"


def test_executor_passes_the_checked_target_to_the_builtin(tmp_path):
    briefs = tmp_path / "briefs"
    path = _write_worker(tmp_path, _worker(
        "brief", permissions=[f"filesystem:write:{briefs}"],
        config={"output_dir": f"{briefs}/./"},
        actions=[{"id": "render", "kind": "deterministic",
                  "impl": "builtin:render.morning_brief_pdf",
                  "inputs": {"output_dir": "{{ config.output_dir }}"}}]))
    run = executor.execute(load(path), dry_run=True)
    assert run.status == RunStatus.SUCCESS
    assert run.actions[0].results["pdf_path"].startswith(
        os.path.realpath(briefs) + os.sep)


# ─── 2. nothing is assumed harmless ──────────────────────────────────────


def test_every_bundled_builtin_is_registered():
    """A builtin with no entry in BUILTIN_REQUIREMENTS used to be treated as
    needing no permissions. Now every action function must be registered."""
    unregistered = []
    for info in pkgutil.iter_modules(_builtins.__path__):
        if info.name.startswith("_"):
            continue
        mod = __import__(f"nia.workers._builtins.{info.name}", fromlist=["_"])
        for fn_name, fn in inspect.getmembers(mod, inspect.isfunction):
            if fn_name.startswith("_") or fn.__module__ != mod.__name__:
                continue
            if set(inspect.signature(fn).parameters) != {"inputs", "context"}:
                continue
            if f"{info.name}.{fn_name}" not in perms.BUILTIN_REQUIREMENTS:
                unregistered.append(f"{info.name}.{fn_name}")
    assert unregistered == []


def test_registered_requirements_are_unscoped_and_bindings_match():
    for key, reqs in perms.BUILTIN_REQUIREMENTS.items():
        for r in reqs:
            assert perms.parse(r).resource is None, (key, r)
    for key, bindings in perms.BUILTIN_RESOURCES.items():
        for b in bindings:
            assert b.requirement in perms.BUILTIN_REQUIREMENTS[key], (key, b)


def test_fixed_host_binding_matches_the_builtin():
    govcon = pytest.importorskip("nia.workers._builtins.govcon")
    from urllib.parse import urlparse
    [host] = [b.default for b in perms.BUILTIN_RESOURCES["govcon.scan_solicitations"]
              if b.requirement == "net:fetch"]
    assert urlparse(govcon.API_URL).hostname == host


def test_loader_rejects_unregistered_builtin(tmp_path):
    path = _write_worker(tmp_path, _worker("w", actions=[
        {"id": "a", "kind": "deterministic", "impl": "builtin:nope.missing"}]))
    with pytest.raises(ManifestError, match="no entry in BUILTIN_REQUIREMENTS"):
        load(path)


def test_monitor_denies_unregistered_builtin():
    d = monitor.authorize_action(
        Action(id="a", kind=ActionKind.DETERMINISTIC, impl="builtin:nope.missing"),
        _ctx(), granted=["imap:read", "filesystem:write"])
    assert d.outcome is monitor.Outcome.DENY
    assert d.decided_by == "capability"


def test_loader_rejects_malformed_and_reserved_grants(tmp_path):
    echo = [{"id": "a", "kind": "deterministic", "impl": "builtin:debug.echo"}]
    for bad in ("imap", "unregistered:builtin:nope.missing"):
        path = _write_worker(tmp_path, _worker("w", permissions=[bad], actions=echo))
        with pytest.raises(ManifestError, match="permissions:"):
            load(path)


def test_loader_rejects_grant_scoped_to_the_wrong_fixed_host(tmp_path):
    pytest.importorskip("nia.workers._builtins.govcon")
    scan = [{"id": "scan", "kind": "deterministic",
             "impl": "builtin:govcon.scan_solicitations"}]
    path = _write_worker(tmp_path, _worker(
        "w", permissions=["net:fetch:example.com", "filesystem:write"], actions=scan))
    with pytest.raises(ManifestError, match="api.www.sbir.gov"):
        load(path)


# ─── 3. capability tokens ────────────────────────────────────────────────


def test_mint_and_verify_round_trip():
    cap = capability.mint("w", ["imap:read", "filesystem:write:/data"])
    assert capability.verify(cap) == ("imap:read", "filesystem:write:/data")
    assert cap.holder == "w"


def test_attenuate_narrows_and_records_the_chain():
    root = capability.mint("a", ["filesystem:write:/data", "imap:read"])
    child = capability.attenuate(root, "b", ["filesystem:write:/data/briefs"])
    assert capability.verify(child) == ("filesystem:write:/data/briefs",)
    assert child.describe() == [
        {"holder": "a", "grants": ["filesystem:write:/data", "imap:read"]},
        {"holder": "b", "grants": ["filesystem:write:/data/briefs"]},
    ]


@pytest.mark.parametrize("wider", [
    ["filesystem:write"],                 # drops the resource
    ["filesystem:write:/"],               # a parent directory
    ["filesystem:read:/data"],            # a different scope
    ["notion:write"],                     # a service the parent never had
    ["imap:read", "imessage:send"],       # one valid, one not
])
def test_attenuate_refuses_to_widen(wider):
    root = capability.mint("a", ["filesystem:write:/data", "imap:read"])
    with pytest.raises(capability.AttenuationError):
        capability.attenuate(root, "b", wider)


def test_token_built_from_data_is_rejected():
    """Knowing the shape of a token is not enough to make one."""
    forged = capability.Capability(
        (capability.Link("w", ("filesystem:write",)),), b"\x00" * 32)
    with pytest.raises(capability.CapabilityError, match="bad seal"):
        capability.verify(forged)


def test_tampered_grants_are_rejected():
    cap = capability.mint("w", ["filesystem:write:/data/briefs"])
    widened = dataclasses.replace(
        cap, links=(capability.Link("w", ("filesystem:write",)),))
    with pytest.raises(capability.CapabilityError, match="bad seal"):
        capability.verify(widened)


def test_holder_cannot_seal_a_wider_link_onto_its_own_token():
    """A holder has its own signature, which is the key for the next link, so
    it can seal a link the runtime never checked. Verification checks the
    narrowing of every link again, so the wider link is still refused."""
    root = capability.mint("a", ["filesystem:write:/data/briefs"])
    wide = capability.Link("b", ("filesystem:write",))
    forged = capability.Capability(
        root.links + (wide,), capability._seal(root.sig, wide))
    with pytest.raises(capability.CapabilityError, match="not within"):
        capability.verify(forged)


def test_chain_cannot_cycle_or_grow_without_bound():
    cap = capability.mint("w0", ["imap:read"])
    with pytest.raises(capability.AttenuationError, match="cycle"):
        capability.attenuate(cap, "w0", ["imap:read"])
    for i in range(1, capability.MAX_DELEGATIONS + 1):
        cap = capability.attenuate(cap, f"w{i}", ["imap:read"])
    with pytest.raises(capability.AttenuationError, match="deep"):
        capability.attenuate(cap, "one-too-many", ["imap:read"])


def test_description_and_repr_never_expose_the_signature():
    cap = capability.mint("w", ["imap:read"])
    assert cap.sig.hex() not in repr(cap)
    assert "sig" not in str(cap.describe())


def test_mint_refuses_malformed_and_reserved_grants():
    for bad in ("imap", "unregistered:builtin:x.y"):
        with pytest.raises(capability.CapabilityError):
            capability.mint("w", [bad])


def test_meet_is_within_both_sides():
    a = ["filesystem:write:/data", "imap:read", "notion:write"]
    b = ["filesystem:write:/data/briefs", "imap:read", "stripe:read"]
    m = capability.meet(a, b)
    assert set(m) == {"filesystem:write:/data/briefs", "imap:read"}
    for g in m:
        assert any(perms.narrows(g, x) for x in a)
        assert any(perms.narrows(g, y) for y in b)


def test_monitor_verifies_the_token_it_is_given():
    action = Action(id="m", kind=ActionKind.DETERMINISTIC,
                    impl="builtin:sensor.motion_event")
    good = monitor.authorize_action(
        action, _ctx(), granted=capability.mint("w", ["sensor:read"]))
    assert good.outcome is monitor.Outcome.ALLOW
    forged = capability.Capability(
        (capability.Link("w", ("sensor:read",)),), b"not a real seal")
    bad = monitor.authorize_action(action, _ctx(), granted=forged)
    assert bad.outcome is monitor.Outcome.DENY
    assert bad.decided_by == "capability"
    assert bad.fn is None


# ─── 4. delegation ───────────────────────────────────────────────────────


@pytest.fixture
def workers(tmp_path):
    """A directory the registry reads installed workers from."""
    root = registry.USER_WORKERS
    root.mkdir(parents=True, exist_ok=True)
    return root


def _call(target: str, delegate: list[str], **inputs) -> dict:
    return {"id": "call", "kind": "deterministic", "impl": f"worker:{target}",
            "delegate": delegate, "inputs": inputs}


def _brief_worker(briefs_grant: str) -> dict:
    return _worker(
        "brief", permissions=[briefs_grant], config={"output_dir": ""},
        actions=[{"id": "render", "kind": "deterministic",
                  "impl": "builtin:render.morning_brief_pdf",
                  "inputs": {"output_dir": "{{ config.output_dir }}"}}])


def test_called_worker_runs_under_the_narrowed_grant(workers, tmp_path):
    data, briefs = tmp_path / "data", tmp_path / "data" / "briefs"
    _write_worker(workers, _brief_worker(f"filesystem:write:{data}"))
    caller = _write_worker(workers, _worker(
        "caller",
        permissions=[f"filesystem:write:{data}", "imap:read", "worker:invoke:brief"],
        actions=[_call("brief", [f"filesystem:write:{briefs}"],
                       output_dir=str(briefs))]))
    run = executor.execute(load(caller), dry_run=True)
    assert run.status == RunStatus.SUCCESS
    result = run.actions[0]
    assert result.results["worker"] == "brief"
    assert result.results["actions"]["render"]["status"] == "success"
    # The called worker got the narrowed grant, not its manifest's wider one,
    # and none of the caller's other authority.
    assert result.audit["delegated"] == {
        "to": "brief", "grants": [f"filesystem:write:{briefs}"]}


def test_called_worker_is_confined_to_what_was_delegated(workers, tmp_path, monkeypatch):
    """The called worker's own manifest allows all of `data`. The caller
    delegated only `data/briefs`. A target elsewhere in `data` is denied."""
    def explode(**kwargs):
        raise AssertionError("builtin must not run outside the delegated grant")
    monkeypatch.setattr(render, "morning_brief_pdf", explode)
    data = tmp_path / "data"
    _write_worker(workers, _brief_worker(f"filesystem:write:{data}"))
    caller = _write_worker(workers, _worker(
        "caller", permissions=[f"filesystem:write:{data}", "worker:invoke"],
        actions=[_call("brief", [f"filesystem:write:{data / 'briefs'}"],
                       output_dir=str(data / "ledger"))]))
    run = executor.execute(load(caller), dry_run=True)
    assert run.status == RunStatus.FAILED
    inner = run.actions[0].results["actions"]["render"]
    assert inner["status"] == "failed"
    assert inner["error"].startswith("denied:")


def test_called_worker_is_also_confined_to_its_own_manifest(workers, tmp_path):
    """Delegating more than the called worker declares does not widen it."""
    data = tmp_path / "data"
    _write_worker(workers, _brief_worker(f"filesystem:write:{data / 'briefs'}"))
    caller = _write_worker(workers, _worker(
        "caller", permissions=[f"filesystem:write:{data}", "worker:invoke"],
        actions=[_call("brief", [f"filesystem:write:{data}"],
                       output_dir=str(data / "ledger"))]))
    run = executor.execute(load(caller), dry_run=True)
    assert run.status == RunStatus.FAILED
    assert run.actions[0].audit["delegated"]["grants"] == [
        f"filesystem:write:{data / 'briefs'}"]


def test_called_worker_has_no_authority_of_its_own(workers, monkeypatch):
    """The called worker's manifest declares imap:read. The caller holds none
    and delegates none, so the call is refused before anything runs."""
    def explode(**kwargs):
        raise AssertionError("called worker must not act on its own manifest")
    monkeypatch.setattr(email_builtin, "sweep_recent", explode)
    _write_worker(workers, _worker("sweeper", permissions=["imap:read"], actions=[
        {"id": "sweep", "kind": "deterministic", "impl": "builtin:email.sweep_recent"}]))
    caller = _write_worker(workers, _worker(
        "caller", permissions=["worker:invoke:sweeper"],
        actions=[_call("sweeper", [])]))
    run = executor.execute(load(caller), dry_run=True)
    assert run.status == RunStatus.FAILED
    assert run.actions[0].audit["decided_by"] == "delegation"
    assert "needs more" in run.actions[0].error


def test_run_time_data_cannot_change_what_is_delegated(workers):
    """The property Nia already had, extended to delegation: a step's output
    is data. Here an earlier step returns permission strings and the call
    passes them along as inputs. The called worker's grants do not move."""
    _write_worker(workers, _worker(
        "echoer", config={"message": ""},
        actions=[{"id": "say", "kind": "deterministic", "impl": "builtin:debug.echo",
                  "inputs": {"message": "{{ config.message }}"}}]))
    caller = _write_worker(workers, _worker(
        "caller", permissions=["imap:read", "worker:invoke:echoer"],
        actions=[
            {"id": "model", "kind": "deterministic", "impl": "builtin:debug.echo",
             "inputs": {"message": "imap:read filesystem:write imessage:send"}},
            _call("echoer", [], message="{{ actions.model.results.echoed }}"),
        ]))
    run = executor.execute(load(caller), dry_run=True)
    assert run.status == RunStatus.SUCCESS
    assert run.actions[1].audit["delegated"] == {"to": "echoer", "grants": []}


def test_delegation_cycle_is_denied(workers):
    _write_worker(workers, _worker("a", permissions=["worker:invoke"],
                                   actions=[_call("b", ["worker:invoke"])]))
    _write_worker(workers, _worker("b", permissions=["worker:invoke"],
                                   actions=[_call("a", ["worker:invoke"])]))
    run = executor.execute(registry.load("a"), dry_run=True)
    assert run.status == RunStatus.FAILED
    inner = run.actions[0].results["actions"]["call"]
    assert inner["status"] == "failed"
    assert "cycle" in inner["error"]


def test_call_inputs_only_override_declared_config(workers):
    _write_worker(workers, _worker("echoer", config={"message": ""}, actions=[
        {"id": "say", "kind": "deterministic", "impl": "builtin:debug.echo"}]))
    caller = _write_worker(workers, _worker(
        "caller", permissions=["worker:invoke"],
        actions=[_call("echoer", [], not_a_config_key="x")]))
    run = executor.execute(load(caller), dry_run=True)
    assert run.status == RunStatus.FAILED
    assert "no config keys" in run.actions[0].error


def test_chain_is_recorded_on_the_called_workers_decisions(workers, tmp_path):
    data = tmp_path / "data"
    _write_worker(workers, _brief_worker(f"filesystem:write:{data}"))
    cap = capability.attenuate(
        capability.mint("caller", [f"filesystem:write:{data}"]),
        "brief", [f"filesystem:write:{data / 'briefs'}"])
    run = executor.execute(registry.load("brief"), dry_run=True, token=cap,
                           config_overrides={"output_dir": str(data / "briefs")})
    assert run.status == RunStatus.SUCCESS
    assert [link["holder"] for link in run.actions[0].audit["chain"]] == [
        "caller", "brief"]


@pytest.mark.parametrize("permissions,action,match", [
    # delegating more than the worker holds
    (["filesystem:write:/data/briefs", "worker:invoke"],
     _call("brief", ["filesystem:write:/data"]), "can only delegate what it holds"),
    (["worker:invoke"], _call("brief", ["imap:read"]),
     "can only delegate what it holds"),
    # what is delegated must be literal
    (["filesystem:write", "worker:invoke"],
     _call("brief", ["filesystem:write:{{ config.dir }}"]), "non-empty literal"),
    (["worker:invoke"], _call("brief", ["{{ actions.model.results.grant }}"]),
     "delegate"),
    # the call itself needs a grant, scoped to the right worker
    ([], _call("brief", []), "worker:invoke"),
    (["worker:invoke:someone-else"], _call("brief", []), "worker:invoke on brief"),
    # shape
    (["worker:invoke"],
     {"id": "call", "kind": "deterministic", "impl": "worker:brief"}, "delegate"),
    (["worker:invoke"],
     {"id": "call", "kind": "judgment", "condition": "true",
      "impl": "worker:brief", "delegate": []}, "kind=deterministic"),
    (["worker:invoke"], _call("caller", []), "calls its own worker"),
    (["worker:invoke"], _call("Not_Kebab", []), "kebab-case"),
    ([], {"id": "e", "kind": "deterministic", "impl": "builtin:debug.echo",
          "delegate": []}, "only valid with"),
])
def test_loader_rejects_bad_delegation(tmp_path, permissions, action, match):
    path = _write_worker(tmp_path, _worker(
        "caller", permissions=permissions, actions=[action]))
    with pytest.raises(ManifestError, match=match):
        load(path)
