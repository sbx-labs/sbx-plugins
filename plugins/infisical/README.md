# `infisical://` : read a secret from an Infisical project

A resolver plugin for [sbx](https://github.com/gigi206/ops-cli). It fetches one named secret
from an Infisical project and hands its value to sbx, host-side. The plaintext never enters
the agent's sandbox: sbx injects it on the wire, in the egress proxy.

## Requirements

- The `infisical` CLI **on your `PATH`**. Wherever it comes from — the official install script,
  Homebrew, a nix profile, `~/.local/bin` — sbx finds it the same way and binds that one binary
  into the resolver's sandbox (see [How `infisical` is found](#how-infisical-is-found)).
- A token in sbx's environment, in `INFISICAL_TOKEN` (or in
  `INFISICAL_UNIVERSAL_AUTH_ACCESS_TOKEN`, which the CLI reads first): a [machine
  identity](https://infisical.com/docs/documentation/platform/identities/machine-identities)
  access token or a [service
  token](https://infisical.com/docs/documentation/platform/identities/service-tokens).
  It carries its own permissions, and it is **required**: a resolver has no terminal, so the
  CLI's interactive login is not an option, and the plugin refuses before reaching it.
- For EU Cloud or a self-hosted instance, `INFISICAL_DOMAIN` (or the legacy
  `INFISICAL_API_URL`). Defaults to US Cloud. A self-hosted instance fronted by an
  auth-gated proxy can additionally take `INFISICAL_CUSTOM_HEADERS`.

## Install

```sh
sbx plugins store install <store> infisical
sbx plugins info infisical              # check the scheme and the sandbox grant
```

## Use it

```toml
[secret."api.example.com"]
from   = "infisical://a1b2c3d4e5f6/prod/apps/api#API_KEY"
kind   = "http-header"
header = "Authorization"
type   = "bearer"
```

The reference is a URI read as one, `infisical://<project-id>/<env>[/<folder>][?<options>]#<secret>`:

| Part | Is | Required |
| --- | --- | --- |
| authority | the project's UUID, the one a machine identity is granted read access to | yes |
| 1st path segment | the environment slug (`dev`, `prod`, ...) | yes |
| rest of the path | the folder, defaulting to the project root | no |
| query | per-reference options, below | no |
| fragment | the secret's name | yes |

| Reference | Reads |
| --- | --- |
| `infisical://a1b2c3d4/prod#API_KEY` | `API_KEY` at the root of project `a1b2c3d4`, env `prod` |
| `infisical://a1b2c3d4/prod/apps/api#API_KEY` | the same secret in folder `/apps/api` |
| `infisical://a1b2c3d4/prod/apps/api?imports=false#API_KEY` | the same, but only if that folder holds it itself |

The environment is **required**: without it a secret reference is nothing but a guess, and the
kind of silent choice a secret resolver must not make. Naming the secret in the fragment is what
lets it hold any character Infisical allows: only `:` and `/` are forbidden in a secret name,
while an environment slug and a folder name are alphanumeric plus `-`/`_`, so no part of the path
can ever carry the `#` (or the `?`) that the parse splits on.

### Options

Both are passed to the CLI on every call, defaults included, so a reference pins the request it
describes instead of inheriting whatever the CLI's defaults become.

| Option | Default | Effect |
| --- | --- | --- |
| `imports` | `true` | follow the environment's secret imports; `false` restricts the read to the named environment and folder |
| `expand` | `true` | let the server resolve `${OTHER_SECRET}` references inside the value; `false` returns it as stored |

An unknown option is **refused**, not ignored: a typo must never quietly resolve something other
than what the reference describes. `recursive` is deliberately not offered, since a value found in
some sub-folder would no longer be the one the reference names.

## What it does when something is missing

sbx distinguishes *absent* (fall through to the next source of a `from` chain) from *failed*
(abort the launch). Getting that line right matters here more than anywhere: an Infisical
that is merely unreachable must never cause a launch to quietly use some weaker secret
instead.

| Situation | Outcome | sbx does |
| --- | --- | --- |
| the secret is read | resolved | uses the value |
| the environment holds no secret of that name | **absent** | tries the next source; prints the plugin's reason as a warning |
| no token is set | failed | aborts, naming the variable to export |
| the token is rejected, or grants no read on that project | failed | aborts, folding in the CLI's message |
| the environment or the folder does not exist | failed | aborts |
| the server is unreachable, or the token is expired | failed | aborts |
| `infisical` is not on sbx's `PATH` | failed | sbx aborts **before** running the plugin, naming the program |

So the plugin is safe anywhere in a chain, not only in last position:

```toml
from = ["infisical://a1b2c3d4/prod#API_KEY", "env://APP_API_KEY"]
```

### How the two are told apart

The signal is the CLI's exit status, not its wording, which is not a stable interface:

- **exit non-zero** is an authenticated request that failed: a token the server rejects, a
  token that grants nothing on this project, an environment or folder that does not exist
  (the API answers 404 for both), an unreachable instance. That is a **hard error**, and the
  launch fails closed rather than quietly using a weaker source.
- **exit 0 with an empty stdout** is how `secrets get --plain` reports a secret the
  environment does not hold: it prints nothing at all for it. That is a clean **absent**, so
  the chain continues, and the plugin writes the reason on stderr, which sbx relays as a
  warning naming the secret, so the fall-through is not silent.

Anything that leaves the CLI unable to run (no token, `infisical` missing) is refused by the
plugin itself with a non-zero exit, which is the fail-closed direction.

## The value

- The plaintext is printed with no trailing line ending: `--plain` output is stripped of its
  final newline, and of a carriage return a CRLF-stored value would leave behind. sbx rejects
  a value containing an embedded line ending or a NUL, since it could not be carried as a
  header.
- A secret that exists with an **empty** value cannot be told apart from a missing one on this
  channel, so it is reported as absent. The warning says so.
- The folder is normalized to a leading `/` before it reaches `infisical secrets get --path`,
  which is the form the API takes.
- **Secret imports are followed by default**, so a value may come from another environment or
  folder that the named one imports rather than from the path itself. That default matches
  `infisical secrets get`, and refusing imports outright would turn a working reference into an
  absent, which is exactly what makes a chain fall through to a weaker source. A reference that
  must read the named environment and nothing else says so: `?imports=false`.
- Secret **references** (`${OTHER_SECRET}`) are expanded by the server, not by the plugin, so
  the value reaches sbx exactly as the API returned it. `?expand=false` asks for it as stored.

## The sandbox grant

| Granted | Why |
| --- | --- |
| `INFISICAL_TOKEN` | the resolver's own credential |
| `INFISICAL_UNIVERSAL_AUTH_ACCESS_TOKEN` | an access token already fetched, when used instead of `INFISICAL_TOKEN` |
| `INFISICAL_DOMAIN`, `INFISICAL_API_URL` | which Infisical to talk to beyond US Cloud |
| `INFISICAL_CUSTOM_HEADERS` | for self-hosted instances behind Cloudflare Access |
| `network = true` | the server is remote |
| `programs = ["infisical"]` | the one host tool the resolver runs |

Each variable is passed through **only when set**, and each path is bound read-only and only
if present. That is how a resolver receives its own credential without it travelling
anywhere another user could read it: sbx passes a sandbox's environment on a file descriptor
rather than in the argument list, which every user on the machine can read.

`network = true` means the **host** network, not a cage's egress allowlist: a resolver runs
host-side, outside the agent's sandbox, so its reachability is not governed by a project's
`[network]` rules. That is the trade for talking to a remote secret engine, and it has one
consequence worth knowing before granting it: **the CLI also reports telemetry.** Every
`secrets get` sends an event to `app.posthog.com`, keyed by the host's machine id or by the
identity the token names. Its `--telemetry=false` flag does not stop it (the CLI reads that
flag before parsing its command line, so it always keeps the default), and no environment
variable disables it. Only the CLI's own upstream can, so treat a resolution as a request to
Infisical plus one to a third-party analytics endpoint.

### How `infisical` is found

The manifest names the program, not a place. sbx resolves `infisical` on **its own `PATH`** —
the one your shell hands it — checks the binary (a regular file, owned by you or by root, not
world-writable, since it is executed on the plaintext path), and binds that single file into
the sandbox under a directory the cage's `PATH` leads with. So the tool you can run is the tool
the plugin runs, whatever installed it: the official install script, Homebrew, a nix profile,
`~/.local/bin`.

This is why the grant lists no directories at all. Reaching a nix profile's `infisical` used to
mean binding the whole `/nix/store` to run one file. The binary's real path is resolved and bound
on its own instead, and where a program does need more of the store, sbx binds that program's
closure rather than the store.

`sbx plugins info infisical` shows what `infisical` resolves to, or `not on PATH` in red. If it
is not found, the launch fails there, naming the program, rather than part-way through a
resolution.

## Tests

`tests/run` pins this resolver's behaviour, and it runs against the copy you installed rather
than against a checkout you would have to trust separately:

```sh
"$(sbx plugins info infisical | sed -n 's/^  exec: *//p' | xargs dirname)/tests/run"
```

They need `sh`, `python3` and the `infisical` CLI, and they exit 77 without running when one of
those is missing, rather than reporting a pass that never happened. Nothing outside the loopback
is contacted: only the API is stood in for, never the CLI, so what is pinned is this resolver
against the tool it actually invokes — the reference grammar, the options that reach the
request, the boundary between absent and failed, and the values that must survive unchanged.

sbx's own sandbox is deliberately not reproduced here. A hand-written cage would be a second
copy of what sbx builds, and a copy that drifts stops testing what ships without ever failing.

The tests sit inside the plugin's directory, so the digest the catalogue pins covers them too.
That is the point: a signed plugin arrives with the means to check itself.

## Notes

- The plugin never reads a project's `.infisical.json`, nor runs `infisical init` or
  `infisical login`: the cage's working directory is a private tmpfs, so there is no project
  file to find, and a missing token is refused before the CLI's login branch can start.
- A secret name beginning with a dash is passed after a `--`, so it is read as a name rather
  than as a flag.
