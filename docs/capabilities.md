# Capabilities: attenuation, confinement, tokens, delegation

How Nia decides what a worker may do, what happens when one worker calls
another, and where the guarantees stop. The code is `nia/runtime/permissions.py`,
`nia/runtime/capability.py`, and `nia/runtime/monitor.py`. The proofs are in
`formal/`.

## Grants

A grant is a string `<service>:<scope>[:<resource>]`.

```yaml
permissions:
  - imap:read                          # no resource: any mailbox
  - filesystem:write:~/.nia/briefs     # only inside this directory
  - net:fetch:api.www.sbir.gov         # only this host
  - worker:invoke:brief                # may call the worker named brief
```

The resource part is compared by kind:

| Service | Resource looks like | Inside means |
|---|---|---|
| `filesystem` | starts with `/` or `~` | the same path or below it, after expanding `~` and resolving `..` and symlinks |
| `net` | a host name | the same host or a subdomain of it |
| anything else | a label | exactly equal |

A `filesystem` resource that is not a path (for example `any-git-repo`) is a
label. A label admits no path.

## Attenuation

`permissions.narrows(child, parent)` is the attenuation order. It holds when the
child has the same service and scope and its resource lies inside the parent's.
A grant with no resource is the widest of its service and scope. Dropping the
resource part widens, so it is never an attenuation.

```
filesystem:write:/data/briefs   narrows   filesystem:write:/data
filesystem:write:/data          narrows   filesystem:write
filesystem:write                does not narrow   filesystem:write:/data
filesystem:write:/data/briefs2  does not narrow   filesystem:write:/data/briefs
```

Everything below is built on this one order. It is reflexive and transitive
(`test_narrows_is_reflexive_and_transitive`), and a narrower grant never admits
or covers more than the grant it narrows
(`test_narrower_grant_never_admits_more`, `test_narrower_grant_never_covers_more`).

## What is checked, and when

The reference monitor makes one decision per action, before anything is
resolved or run.

1. **Capability.** The token the run holds is verified, and its grants must
   cover every requirement the action's impl registered in
   `BUILTIN_REQUIREMENTS`. Otherwise DENY. A builtin with no entry in that
   table is denied. It is not assumed to need nothing.
2. **Gates.** `when`, and `condition` for judgment steps. A false gate is a
   SKIP.
3. **Resource.** The action's inputs are rendered. For a builtin with an entry
   in `BUILTIN_RESOURCES`, the concrete target is computed (for example the
   resolved `output_dir`) and some grant must admit it. Otherwise DENY. The
   builtin then receives the resolved target that was checked, not the raw
   input.
4. **Delegation**, for `impl: worker:<name>` only. See below.

The category check also runs at manifest load, as before. So does the resource
check for targets that are fixed (a hardcoded host, the name of a called
worker), and the check that a worker delegates only what it holds.

### Which builtins are confined by resource today

| Builtin | Requirement | Target |
|---|---|---|
| `render.morning_brief_pdf` | `filesystem:write` | input `output_dir`, default `~/.nia/briefs` |
| `govcon.scan_solicitations` | `filesystem:write` | input `state_file`, default `~/.nia/govcon_seen.json` |
| `govcon.scan_solicitations` | `net:fetch` | fixed host `api.www.sbir.gov` |
| `worker:<name>` | `worker:invoke` | the name |

Every other builtin is checked by category only. A resource part on its grant
(such as `filesystem:read:any-git-repo` for `notion.git_sync`) documents intent
and is not enforced. Adding a builtin to `BUILTIN_RESOURCES` is how that
changes.

## Capability tokens

A run's authority is a `Capability`, not a list. It is a chain of links, each
naming a holder and that holder's grants, sealed with an HMAC chain.

- `mint(holder, grants)` makes a root token. The executor mints one per run
  from the manifest.
- `attenuate(token, holder, grants)` derives a child. Every child grant must
  narrow a parent grant. No operation widens.
- `verify(token)` checks the seal, then checks the narrowing of every link
  again, and returns the last link's grants. The monitor calls it on every
  dispatch.

The seal is the macaroon construction: the root link is signed with the runtime
key, and each later link is signed with the signature before it. A holder can
attenuate without the runtime key. Nobody can make or extend a chain from data.

### The trust boundary

The runtime key is random per process and is never written to disk. A token is
valid only inside the process that minted it.

The seal protects against data. Manifest text, action inputs, model output, and
persisted run files cannot be turned into a valid token, and a token cannot be
edited into a wider one.

The seal does not protect against Python code running in the same process. Such
code could call `mint`. This is the boundary the monitor already states for
itself: Python cannot make it airtight, it makes a bypass obvious.

A token's signature is a bearer secret. Audit records carry the chain of
holders and grants and never the signature.

## Delegation

A worker calls another with `impl: worker:<name>` and a `delegate:` list.

```yaml
name: caller
permissions:
  - filesystem:write:~/.nia
  - imap:read
  - worker:invoke:brief

actions:
  - id: make-brief
    kind: deterministic
    impl: worker:brief
    delegate:
      - filesystem:write:~/.nia/briefs
    inputs:
      output_dir: "~/.nia/briefs"       # overrides the called worker's config
```

The rules:

- **The called worker gains nothing from its own manifest.** It runs under the
  token the monitor builds for the call and nothing else. When it is called,
  its manifest's `permissions:` can only limit what it holds, never add to it
  (see the meet rule below).
- **Delegation only narrows.** Every `delegate:` entry must narrow one of the
  caller's grants. This is checked at load, at dispatch, and again by `verify`
  on every action the called worker runs.
- **The called worker is also held to its own manifest.** Its grants are the
  meet of what was delegated and what its manifest declares. Delegating more
  than it declares does not widen it.
- **The call is all or nothing.** If the delegated grants do not cover what the
  called worker's actions require, the call is denied before any of them runs.
- **`delegate:` is literal.** It is not templated. `inputs` are data: they
  override config keys the called worker already declares, and nothing else.
  So nothing a run computes, a model's output included, can change what is
  handed over.
- **The call needs a grant.** The caller must hold `worker:invoke`, or
  `worker:invoke:<name>` for that name.
- **Chains are finite.** A worker may not appear twice in a chain, and a chain
  holds at most four delegations.

In the example, `brief` can write under `~/.nia/briefs` and nowhere else, even
though the caller could write anywhere under `~/.nia`. It cannot read mail,
though the caller can.

## What is proved

In `formal/`, checked by `lake build`:

- `execute_containment`: every invoked action has its requirements covered by
  the grants of the run.
- `execute_confinement`: every invoked action had every concrete demand
  admitted by a grant, in the context it ran in.
- `delegated_run_within_root`: for any valid delegation chain, every action
  invoked at the end of the chain was already authorized by the grants at the
  root. Delegation cannot amplify.

The proofs are about a Lean model, and they treat the string relations
(`narrows`, `admits`) as abstract. The three properties of those relations that
the delegation theorem assumes are tested against the Python, not proved. See
`formal/README.md` for the full statement of scope.

## What this does not do

- **No syscall confinement.** The monitor checks the target a builtin is about
  to be handed. It does not observe what the builtin then does. A bundled
  builtin is trusted to act on the target it was given. Real sandboxing is
  Phase II research.
- **Check then use.** A path is resolved when it is checked. A symlink swapped
  in between the check and the write is not caught.
- **No tokens across processes or machines.** See the next section.
- **No revocation and no expiry.** A token lives as long as its run.

## Macaroons, UCAN, and ZCAP LD

The token design was chosen against three existing families. This is the
reasoning, so it can be revisited when the constraints change.

**Macaroons** (Birgisson et al., NDSS 2014). A bearer token sealed by chained
HMACs. The holder can add restrictions without contacting the issuer.
Verification needs the root secret, so the party that issues is the party that
verifies.

**UCAN** (User Controlled Authorization Networks). Tokens are signed with
public keys. Principals are identified by DIDs. A delegation names an issuer
and an audience and carries or references the proofs it derives from, and each
delegation must be a subset of its proofs. Anyone holding the chain can verify
it with no shared secret and no call to the issuer.

**ZCAP LD** (Authorization Capabilities for Linked Data, a W3C community
draft). Capabilities are JSON LD documents linked to a parent capability, with
caveats, delegated and invoked through linked data signatures. The same object
capability model as UCAN, expressed in the linked data stack.

Why Nia uses the macaroon seal today:

- There is one authority, the runtime, and it is also the only verifier. The
  one thing public key chains add, verification by a party that does not share
  a secret with the issuer, has no user yet.
- Workers are not principals. They have no keys and no identity beyond a name
  in a manifest. UCAN and ZCAP LD both start from keyed principals.
- Everything happens in one process. An HMAC chain is a few lines of the
  standard library, which matters for a runtime that is a verification target.

What Nia takes from all three is the rule that matters: authority is a chain,
each step can only narrow, and the verifier checks every step.

What Nia does not implement from macaroons: third party caveats, and a wire
format. Restrictions are carried as narrowed grants, one list per link, and not
as accumulated caveat predicates.

When to switch:

- **Workers in separate processes or sandboxes** (Phase II). The token then
  crosses a boundary. A persisted runtime key keeps the macaroon design
  working, at the cost of a new secret to inventory and rotate.
- **Remote workers, or delegation between machines** (the v0.3 roadmap item).
  The verifier is no longer the issuer. That is the case UCAN is built for, and
  the chain and narrowing rule here map onto it directly: a link becomes a
  signed delegation, `narrows` becomes the subset check.
- **Interop with verifiable credentials or other linked data systems.** That is
  the case for ZCAP LD.
