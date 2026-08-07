# `keepassxc://` — read secrets from a KeePassXC database

A resolver plugin for [sbx](https://github.com/gigi206/ops-cli). It reads one attribute of one
entry from a KeePassXC database and hands the value to sbx, host-side. The plaintext never enters
the agent's sandbox: sbx injects it on the wire, in the egress proxy.

## Requirements

- `keepassxc-cli` **on your `PATH`** (package `keepassxc`). Wherever it comes from — a distro
  package, Homebrew, `~/.local/bin` — sbx finds it the same way and binds that one binary into
  the resolver's sandbox. One install needs more: see [How `keepassxc-cli` is
  found](#how-keepassxc-cli-is-found).
- A database whose unlocking factors are **on disk**, beside it. A resolver runs with stdin
  closed and can never prompt — see [How a database is unlocked](#how-a-database-is-unlocked).

## Install

```sh
sbx plugins store install <store> keepassxc
sbx plugins info keepassxc            # check the scheme and the sandbox grant
```

## Set up a vault

The vault lives under your home, in **`~/.sbx/keepass/`** — or anywhere else, with
`SBX_KEEPASS_DIR` (see [the sandbox grant](#the-sandbox-grant)).
Those are the only directories the plugin's manifest binds into its sandbox, so a database
anywhere else is invisible to it.

```sh
mkdir -p ~/.sbx/keepass && chmod 700 ~/.sbx/keepass
keepassxc-cli db-create --set-key-file ~/.sbx/keepass/agents.key ~/.sbx/keepass/agents.kdbx
keepassxc-cli add --no-password -k ~/.sbx/keepass/agents.key -g ~/.sbx/keepass/agents.kdbx ci/github
```

### How a database is unlocked

Each database is unlocked by the files carrying **its own name**, in the same directory:

| Files beside `agents.kdbx` | Unlocked with |
| --- | --- |
| `agents.key` | that key file alone |
| `agents.pass` (one line: the master password) | that password |
| both | both |
| neither | refused, saying so |

Naming them per database is what lets one project read several vaults without a global setting
deciding which credential belongs to which. An existing password-protected database therefore
works as it is: drop its master password in a `.pass` file next to it, and it still opens the
usual way in the KeePassXC GUI.

A stored master password protects nothing a key file would not — both sit next to the database.
Either way the vault is only as private as the directory holding it, so keep it out of a
synchronised or backed-up folder, and keep it **separate from your personal database**: put in it
only the entries agents may read.

## Use it

```toml
[secret."api.github.com"]
from   = "keepassxc://agents.kdbx/ci/github"
kind   = "http-header"
header = "Authorization"
type   = "bearer"
```

The reference is `keepassxc://<database>/<entry>[#<attribute>]`:

| Reference | Reads |
| --- | --- |
| `keepassxc://agents.kdbx/ci/github` | the `password` of entry `ci/github` |
| `keepassxc://agents.kdbx/ci/github#username` | its `username` |
| `keepassxc://agents.kdbx/ci/github#Token` | a custom attribute named `Token` |

The database name comes first and is **required**: a KeePassXC entry path contains `/` of its own
(its groups), so splitting on the first `/` is the only unambiguous rule. The attribute is split
off the **last** `#`, so an entry title containing one still works.

### Several databases

Name a different database per secret — they may even sit in different bound directories:

```toml
[secret."api.github.com"]
from = "keepassxc://personal.kdbx/dev/github"

[secret."gitlab.example.com"]
from = "keepassxc://work.kdbx/ci/token"
```

## What it does when something is missing

sbx distinguishes *absent* (fall through to the next source of a `from` chain) from *failed*
(abort the launch). This plugin maps them like this:

| Situation | Outcome | sbx does |
| --- | --- | --- |
| entry and attribute found | resolved | uses the value |
| no such entry | **absent** | tries the next source; prints the reason as a warning |
| no such attribute | **absent** | idem |
| attribute present but empty | **absent** | idem |
| database missing, or in no bound directory | failed | aborts, naming the path |
| neither `.key` nor `.pass` beside the database | failed | aborts, naming both |
| database does not open with those factors | failed | aborts |
| `keepassxc-cli` is not on sbx's `PATH` | failed | sbx aborts **before** running the plugin, naming the program |
| it is bound but cannot start (missing libraries) | failed | aborts, naming the sandbox as the cause |

So the plugin is safe anywhere in a chain, not only in last position:

```toml
from = ["keepassxc://agents.kdbx/ci/github", "env://GITHUB_TOKEN"]
```

## How `keepassxc-cli` is found

The manifest names the program, not a place. sbx resolves `keepassxc-cli` on **its own `PATH`** —
the one your shell hands it — checks the binary (a regular file, owned by you or by root, not
world-writable, since it is executed on the plaintext path), and binds that single file into the
sandbox under a directory the cage's `PATH` leads with. So the tool you can run is the tool the
plugin runs, whatever installed it.

A `keepassxc-cli` **built by nix** needs more than its own file: it links against Qt libraries
that live in `/nix/store`. Nothing has to be configured for it. sbx reads exactly which store
paths the resolved program needs and binds those, so a nix build works with no `/nix/store` in
the manifest, and a packaged build never pays for the question.

`sbx plugins info keepassxc` shows what `keepassxc-cli` resolves to, or `not on PATH` in red.

## Why the factors must be on disk

A resolver runs with **stdin closed** — it cannot prompt, and nothing in sbx can type a master
password for it. Whatever unlocks the database must therefore already be readable by the plugin:
a key file, or a password file it pipes to `keepassxc-cli` itself.

That is also why the state of the KeePassXC GUI is irrelevant. A database open on your desktop is
open *in that process's memory*; the file on disk stays encrypted, and this plugin only ever reads
the file. Reading a vault that is unlocked in the GUI would need an IPC channel to it (its Secret
Service or browser interface), which this plugin does not use.

The practical consequence: **do not point this at your personal database**. Its master password
would sit in a file, unlocking everything you own, to hand one token to an agent. Keep a separate
vault for agents.

## Notes

- Opening, locking or closing the database in the KeePassXC GUI has **no effect**: each
  resolution opens the file again, and the `.kdbx.lock` the GUI leaves is not in the way.
  Saving from the GUI replaces the file; the next resolution reads the new one.
- The plugin's sandbox has no network and no `/etc`. Beyond the declared `keepassxc-cli`, only
  real binaries under `/usr` are reachable — anything routed through `/etc/alternatives` (such
  as `awk`) is a dangling symlink there, which is why this resolver is plain shell built-ins.
- `SBX_KEEPASS_DIR` puts the vault wherever you like: it is declared in `allow_env_paths`, so sbx
  passes the variable through **and** binds the directory it names. Nothing has to be added to
  `allow_paths`, and the plugin stays the signed one — editing an installed manifest would mark it
  MODIFIED and be undone by the next reinstall. The value must be an absolute path.

## Tests

`tests/run` pins this resolver's behaviour, and it runs against the copy you installed rather
than against a checkout you would have to trust separately:

```sh
"$(sbx plugins info keepassxc | sed -n 's/^  exec: *//p' | xargs dirname)/tests/run"
```

They need `sh` and `keepassxc-cli`, and exit 77 without running when it is missing, rather than
reporting a pass that never happened. Nothing is faked: real `.kdbx` databases are built with the
real keepassxc-cli in a throwaway directory and removed afterwards, which is what makes the
unlocking matrix worth testing — a key file, a password file, both, and neither are four
different paths through the resolver. No database of yours is opened.

sbx's own sandbox is deliberately not reproduced. A hand-written cage would be a second copy of
what sbx builds, and a copy that drifts stops testing what ships without ever failing. What sbx
puts around a resolver is sbx's to test; what the resolver does with a reference, a reply and a
failure is what these pin.

The tests sit inside the plugin's directory, so the digest the catalogue pins covers them too.
That is the point: a signed plugin arrives with the means to check itself.
