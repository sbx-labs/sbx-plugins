# `openbao://` — read a field from an OpenBao KV secret

A resolver plugin for [sbx](https://github.com/gigi206/ops-cli). It fetches one field of an
OpenBao KV secret and hands its value to sbx, host-side. The plaintext never enters the agent's
sandbox: sbx injects it on the wire, in the egress proxy.

[OpenBao](https://openbao.org/) is the Linux Foundation fork of HashiCorp Vault. Its CLI is
`bao`, and it keeps the upstream token file (`~/.vault-token`). If you run Vault rather than
OpenBao, use the `vault://` plugin instead — the two are separate schemes on purpose, so a
reference says which server it means.

## Requirements

- The `bao` CLI **on your `PATH`**. Wherever it comes from — a distro package, Homebrew, a nix
  profile, `~/.local/bin` — sbx finds it the same way and binds that one binary into the
  resolver's sandbox. Nothing to configure (see [The sandbox grant](#the-sandbox-grant)).
- `BAO_ADDR`, and a credential: either `BAO_TOKEN` in sbx's environment, or a `~/.vault-token`
  file (what `bao login` writes).

## Install

```sh
sbx plugins store install <store> openbao
sbx plugins info openbao              # check the scheme, the grant, and that `bao` resolves
```

## Use it

```toml
[secret."api.example.com"]
from   = "openbao://secret/myapp#password"
kind   = "http-header"
header = "Authorization"
type   = "bearer"
```

The reference reads as a URI: `openbao://<mount>/<path>[?version=<n>]#<field>`.

| Part | Is | Example |
| --- | --- | --- |
| authority | the KV mount | `secret` |
| path | the secret under it | `myapp`, `team/ci` |
| query | options, see below | `?version=3` |
| fragment | the field to read | `password` |

| Reference | Reads |
| --- | --- |
| `openbao://secret/myapp#password` | the `password` field of `secret/myapp` |
| `openbao://secret/team/ci#token` | the `token` field of `secret/team/ci` |
| `openbao://secret/myapp?version=3#password` | that field **as of version 3** (KV v2 only) |

The `#<field>` part is **required**. A KV secret holds several fields, and guessing which one
is meant is exactly the kind of silent choice a secret resolver must not make.

### Options

| Option | Values | Default | Does |
| --- | --- | --- | --- |
| `version` | a positive integer | the current version | reads that version of the secret |

An unknown option, or a `version` that is not a positive integer, is **refused** rather than
ignored — so a misspelled `?vesrion=3` can never be read as "the current value, silently".

`?version=` needs a **KV v2** mount. On a KV v1 mount the plugin refuses the reference, because
`bao` would otherwise *ignore* the flag and return the current value with a success status: you
would ask for version 3 and receive whatever is current, with nothing to tell you. The check
costs one `bao kv metadata get`, and only when you use the option. A token allowed to read the
data but not the metadata still works — that case is distinguishable from a KV v1 mount, and
only the KV v1 answer refuses.

### On `#`

The field is split off the **last** `#`, the rule sbx's own `sops://<file>#<key>` uses. OpenBao
constrains neither side — a path and a field name may each contain a `#` — so no rule can make
every reference unambiguous. The consequence is worth stating plainly: a secret whose **path**
contains a `#` is addressable, and a **field** whose name contains one is not. There is no
escape syntax; rename such a field.

## What it does when something is missing

sbx distinguishes *absent* (fall through to the next source of a `from` chain) from *failed*
(abort the launch). Getting that line right matters here more than anywhere: a server that is
merely unreachable must never cause a launch to quietly use some weaker secret instead.

| Situation | Outcome | sbx does |
| --- | --- | --- |
| the field is read | resolved | uses the value |
| the secret does not carry that field | **absent** | tries the next source; prints the reason as a warning |
| no secret at that path | **absent** | idem |
| the requested version was never written, or was destroyed | **absent** | idem |
| the token is rejected, or a policy denies the read | failed | aborts, folding in OpenBao's message |
| the mount does not exist | failed | aborts |
| the server is unreachable or sealed | failed | aborts |
| `?version=` on a KV v1 mount | failed | aborts, saying to drop the option |
| `bao` is not on sbx's `PATH` | failed | sbx aborts **before** running the plugin, naming the program |

So the plugin is safe anywhere in a chain, not only in last position:

```toml
from = ["openbao://secret/myapp#password", "env://APP_PASSWORD"]
```

### How the two are told apart

Not by reading OpenBao's wording, which is not a stable interface, but by status codes:

- **Exit 1** from `bao kv get` is the field the secret does not carry. That is an absent on its
  own, with nothing more to ask.
- **Every other failure shares exit 2**, whatever the cause. To tell them apart the plugin asks
  the server one question: *can this token see the mount that path lives under?*
  (`bao read sys/internal/ui/mounts/<path>`).
  - **it succeeds** — the server answered, the token is valid, the mount is readable. The failed
    read was therefore about the path or the version: a clean absent, and the chain continues.
  - **it fails** — a rejected token, a denying policy, a mount that is not there, or no answer
    at all: a hard error, and the launch fails closed.

That question goes through `bao` itself rather than a hand-rolled HTTP request, which is what
keeps it on exactly the terms the read used: the same token resolution, the same `BAO_CACERT`
and `BAO_SKIP_VERIFY`, the same `BAO_NAMESPACE`. A separate HTTP client would have to restate
all of it, and every restatement is a chance to disagree with the read it explains.

If your server uses a private CA, set `BAO_CACERT`. Nothing else is needed: it is declared in
`allow_env_paths`, so sbx passes the variable through **and** binds the certificate it names. That
is the point of the field — the manifest cannot know where your CA lives, and editing an installed
manifest to say so would mark the plugin MODIFIED and be undone by the next reinstall.

## The sandbox grant

| Granted | Why |
| --- | --- |
| `programs = ["bao"]` | the one host tool the resolver runs |
| `network = true` | the server is remote |
| `BAO_ADDR` | the server to reach |
| `BAO_TOKEN` | the resolver's own credential |
| `BAO_NAMESPACE` | the namespace, where the deployment uses them |
| `BAO_SKIP_VERIFY` | so every call trusts the same TLS material |
| `BAO_CACERT` (`allow_env_paths`) | passed through **and** the certificate it names is bound |
| `~/.vault-token` | the credential `bao login` writes, used when `BAO_TOKEN` is unset |

Each variable is passed through **only when set**, and each path is bound read-only and only if
present. That is how a resolver receives its own credential without it travelling anywhere
another user could read it: sbx passes a sandbox's environment on a file descriptor rather than
in the argument list, which every user on the machine can read.

`network = true` means the **host** network, not a cage's egress allowlist: a resolver runs
host-side, outside the agent's sandbox, so its reachability is not governed by a project's
`[network]` rules. That is the trade for talking to a remote secret engine, and it is worth
knowing before granting it.

### How `bao` is found

The manifest names the program, not a place. sbx resolves `bao` on **its own `PATH`** — the one
your shell hands it — checks the binary (a regular file, owned by you or by root, not
world-writable, since it is executed on the plaintext path), and binds that single file into the
sandbox under a directory the cage's `PATH` leads with. So the tool you can run is the tool the
plugin runs, whatever installed it, and no directory of guesses is bound.

This is why there is no `/nix/store` in the grant. Reaching a nix profile's `bao` used to mean
binding the whole store to run one file. The binary's real path is resolved and bound on its own
instead, and where a program does need more of the store, sbx binds that program's closure rather
than the store.

`sbx plugins info openbao` shows what `bao` resolves to, or `not on PATH` in red. If it is not
found, the launch fails there, naming the program, rather than part-way through a resolution.

## Notes

- `HOME` inside the sandbox is a private tmpfs, so `bao` would look for its token file there.
  The script restores the host home from the mount the manifest bound, read out of
  `/proc/self/mountinfo`: sbx binds each granted path at its real path, so the token file
  identifies the home exactly — including a home outside `/home`, such as `/root` or a
  Silverblue `/var/home`.
- The value is printed with no trailing newline added, and sbx rejects a value containing a
  line ending or a NUL, since it could not be carried as a header.
- KV v1 and v2 both work for a plain read: the reference is the path you would give
  `bao kv get`, and the CLI resolves the engine version itself. Only `?version=` is v2-only.

## Tests

`tests/run` pins this resolver's behaviour, and it runs against the copy you installed rather
than against a checkout you would have to trust separately:

```sh
"$(sbx plugins info openbao | sed -n 's/^  exec: *//p' | xargs dirname)/tests/run"
```

They need `sh` and the `bao` CLI, and exit 77 without running when it is missing, rather than
reporting a pass that never happened. The server is a real `bao server -dev` on the loopback, not
a stand-in for bao(1): this resolver is built almost entirely out of that CLI's exit status, so a
faked one would pin the plugin against a reproduction of the thing under test. It is also what
keeps the fork's behaviour a measurement rather than an assumption — this suite and the vault
plugin's can disagree, and one goes red while the other stays green if OpenBao ever diverges.

sbx's own sandbox is deliberately not reproduced. A hand-written cage would be a second copy of
what sbx builds, and a copy that drifts stops testing what ships without ever failing. What sbx
puts around a resolver is sbx's to test; what the resolver does with a reference, a reply and a
failure is what these pin.

The tests sit inside the plugin's directory, so the digest the catalogue pins covers them too.
That is the point: a signed plugin arrives with the means to check itself.
