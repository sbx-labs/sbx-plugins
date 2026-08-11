# `bitwarden://` : read a field of a Bitwarden vault item

A resolver plugin for [sbx](https://github.com/gigi206/ops-cli). It reads one field of one item
out of the Bitwarden vault the `bw` CLI keeps on disk, and hands the value to sbx, host-side. The
plaintext never enters the agent's sandbox: sbx injects it on the wire, in the egress proxy.

It works against Bitwarden's cloud, a self-hosted Bitwarden, or a compatible server such as
Vaultwarden, because it never talks to any of them: whichever one your CLI is logged in to is the
one that filled the vault it reads.

## Requirements

- The `bw` CLI **on your `PATH`**, as a self-contained binary (see [How `bw` is
  found](#how-bw-is-found)), and `jq` beside it.
- An account already logged in on the host: `bw login`, then `bw sync` whenever you want the
  vault this resolver reads to catch up. The resolver has no network of its own, so it never
  syncs and never logs in.
- A credential in sbx's environment, either:
  - `BW_SESSION`, the key `bw unlock --raw` prints, or
  - `BW_PASSWORD`, the master password, which the resolver then unlocks with itself.

  `BW_SESSION` wins when both are set. Neither set is a refusal, not an absent: a resolver has no
  terminal, so there is no third way, and inventing one would mean guessing.

## Install

```sh
sbx plugins store install <store> bitwarden
sbx plugins info bitwarden              # check the scheme and the sandbox grant
```

## Use it

```toml
[secret."api.example.com"]
from   = "bitwarden://demo-app#field:api-token"
kind   = "http-header"
header = "Authorization"
type   = "bearer"
```

The reference is a URI read as one, `bitwarden://<item>[#<field>]`:

| Part | Is | Required |
| --- | --- | --- |
| authority | the item: its title, or its id | yes |
| fragment | the field, defaulting to `password` | no |

| Reference | Reads |
| --- | --- |
| `bitwarden://demo-app` | the password of the item titled `demo-app` |
| `bitwarden://demo-app#username` | its username |
| `bitwarden://demo-app#field:api-token` | its custom field named `api-token` |
| `bitwarden://e368ae7a-af2c-4181-8416-1d7da4052347` | the same item, named by its id |

The item is a **search term** when it is not an id, and `bw get` returns exactly one result or
none: a term matching two items is refused, listing their ids, so the reference can be made
precise. Naming an item by its id is the form that can never become ambiguous later.

### The fields

| Field | Is |
| --- | --- |
| `password` | the item's password, and the default when the reference names no field |
| `username` | its username |
| `uri` | its first URI |
| `totp` | a **generated** code, from the item's TOTP secret |
| `notes` | its notes, which is where a secure note keeps its body |
| `field:<name>` | the custom field of that name |

A custom field is named `field:<name>` rather than by its bare name so that a custom field
someone called `password` stays distinct from the item's actual password. Two custom fields with
one name is a real vault state, and it is **refused** rather than resolved by position: an
arbitrary winner would make the value depend on the order the CLI happens to print.

### Where the `#` splits, and what that costs

The field is split off the **last** `#`, the rule `sops://file#key` and `vault://path#field` use.
An item's title is free-form and is what a reference is normally written with, so it is the side
that must be able to hold anything.

- An item whose title holds a `#` is addressable by naming the field explicitly:
  `bitwarden://tag#1#password` reads the item `tag#1`. Left to the default, the text after the
  `#` is read as a field name and the reference is refused.
- A **custom field** whose name holds a `#` is not addressable at all. That is the residual, and
  it lands there because a field name is the part this grammar keeps to a closed set, and because
  an item can always be named by its id instead, which no field can.

## What it does when something is missing

sbx distinguishes *absent* (fall through to the next source of a `from` chain) from *failed*
(abort the launch). Getting that line right matters here more than anywhere: a locked vault says
nothing about whether the vault holds the secret, so falling through on one would quietly hand
the launch a weaker credential.

| Situation | Outcome | sbx does |
| --- | --- | --- |
| the field is read | resolved | uses the value |
| no item of that name, or the item has no such field | **absent** | tries the next source; prints the plugin's reason as a warning |
| the item holds that field, empty | **absent** | the same |
| the term matches more than one item | failed | aborts, listing the ids the CLI found |
| the item has two custom fields of that name | failed | aborts |
| no `BW_SESSION` and no `BW_PASSWORD` | failed | aborts, naming both |
| the session is stale, or from another vault | failed | aborts, saying the vault is locked |
| nothing is logged in on the host | failed | aborts, naming `bw login` |
| no vault on disk at all | failed | aborts, naming `bw login` and `BITWARDENCLI_APPDATA_DIR` |
| `bw` or `jq` is not on sbx's `PATH` | failed | sbx aborts **before** running the plugin, naming the program |

So the plugin is safe anywhere in a chain, not only in last position:

```toml
from = ["bitwarden://demo-app#field:api-token", "env://APP_API_KEY"]
```

### How the two are told apart

The signal is the CLI's exit status first: a read that succeeds exits zero with the value on
stdout, and everything else exits non-zero. What the failure *means* is then read from the one
message the CLI has for an absence, `Not found.`, which it prints both for an item it cannot find
and for an item that has no such field. Every other message is a hard error, including the ones
this plugin recognizes only to say something more useful about them (`Vault is locked.`, `You are
not logged in.`).

That direction is deliberate. If a future CLI words its absence differently, this plugin stops
falling through and starts failing the launch, which is the safe way for the distinction to
break.

## The value

- The plaintext is printed with no trailing line ending, and a carriage return a CRLF-imported
  value would leave behind is dropped. sbx rejects a value containing an embedded line ending or
  a NUL, since it could not be carried as a header.
- A field that exists but is empty is reported as **absent**: the CLI answers an empty field the
  same way it answers a missing one, so the two cannot be told apart on this channel, and the
  warning says so.
- A `totp` field is a code generated at resolution time, from the item's TOTP secret. It is valid
  for the length of one TOTP step, which makes it useful for a request made straight away and
  useless for anything cached.

## The vault it reads, and the copy it makes

The vault is the encrypted one the CLI keeps in its application directory, which your own
`bw sync` fills. Two consequences worth stating plainly:

- **An item added since your last `bw sync` is not there yet.** The resolver has no network (see
  the grant below), so it cannot fetch it. `bw sync` on the host is what moves the line forward.
- **The vault is copied before it is read.** `bw` writes to its own data file on every read and
  creates a lock directory beside it, and sbx binds a granted path read-only, so the CLI cannot
  be pointed at the bound copy: it fails on the lock. The encrypted vault is copied into the
  cage's `HOME`, a private tmpfs that exists for one resolution and is gone with it, and the CLI
  is pointed at the copy. What is copied is the encrypted vault; the key that opens it is the
  credential, which never touches disk.

Your own vault file is therefore never modified by a resolution, which the test suite pins.

## The sandbox grant

| Granted | Why |
| --- | --- |
| `programs = ["bw", "jq"]` | the CLI, and the JSON reader a custom field needs |
| `allow_paths` on `~/.config/Bitwarden CLI` | the encrypted vault, at the location the CLI uses by default |
| `BW_SESSION`, `BW_PASSWORD` | the resolver's own credential |
| `BITWARDENCLI_APPDATA_DIR` | a vault kept somewhere else: passed through **and** bound |
| `NODE_EXTRA_CA_CERTS` | the private CA a self-hosted server is behind, on the same terms |
| `network = false` | there is nothing to talk to: the vault is already on disk |

Each variable is passed through **only when set**, and each path is bound read-only and only if
present. That is how a resolver receives its own credential without it travelling anywhere
another user could read it: sbx passes a sandbox's environment on a file descriptor rather than
in the argument list, which every user on the machine can read. The master password is handed to
`bw unlock --passwordenv`, which names the variable, for the same reason.

`network = false` is the part worth dwelling on. A resolver holding the key to a whole vault runs
in an **empty network namespace**: it has no egress at all, so it can neither be talked into
fetching something nor into sending one. It costs the sync, and nothing else: reading, unlocking
and generating a TOTP all happen against the local file, which the test suite proves by stopping
the server before a single assertion runs.

### Where the vault is found

`BITWARDENCLI_APPDATA_DIR` is the CLI's own way of moving its application directory, so setting
it both tells the CLI where the vault is and gives the sandbox access to it: a second account, a
vault on another volume, a directory a script maintains. It has to be an **absolute** path.

With the variable unset, the resolver looks for the default directory among the paths sbx bound
into its sandbox. That directory cannot be derived from `$HOME` inside the cage, which is a
private tmpfs, so it is discovered from `/proc/self/mountinfo` instead: sbx binds a granted path
at its real host location, and a mount point named `Bitwarden CLI` holding a `data.json` is the
vault. (A space in a mount point is escaped in that file, which is exactly the case here.)

### How `bw` is found

The manifest names the programs, not places. sbx resolves `bw` and `jq` on **its own `PATH`**,
the one your shell hands it, checks each binary (a regular file, owned by you or by root, not
world-writable, since it is executed on the plaintext path), and binds that single file into the
sandbox under a directory the cage's `PATH` leads with.

One consequence to know before installing: sbx binds the **resolved file**, and under
`/nix/store` its closure. A bare interpreter script outside the store cannot work, because its
interpreter is not in the cage. So use `bw` as a self-contained binary:

- the official download from Bitwarden (a single executable),
- `nix:bitwarden-cli`, whose closure sbx binds with it,
- a snap or package that ships one executable rather than a `node` script.

`jq` is needed even by a reference that never asks for a custom field, because a declared program
that resolves to nothing fails the launch. A machine without it supplies one from your config,
which is what that mechanism is for:

```toml
[plugin.bitwarden]
programs = { jq = "nix:jq" }
```

`sbx plugins info bitwarden` shows what each program resolves to right now, or `not on PATH` in
red, so the answer comes before the first secret rather than during it.

## Tests

`tests/run` pins this resolver's behaviour, and it runs against the copy you installed rather
than against a checkout you would have to trust separately:

```sh
"$(sbx plugins info bitwarden | sed -n 's/^  exec: *//p' | xargs dirname)/tests/run"
```

They need `sh`, `bw`, `jq`, `python3`, `openssl` and docker with the compose plugin, and they
exit 77 without running when one is missing, rather than reporting a pass that never happened.

The CLI is never faked: a real Bitwarden-compatible server (Vaultwarden) is started on the
loopback, in a container whose storage is a tmpfs, and the suite creates an account, fills a
vault through the real `bw`, and throws all of it away. Standing in for the server would have
meant standing in for Bitwarden's cryptography, which is most of what the CLI does. Nothing of
yours is touched: not your vault, not your session, not your account.

Then the server is **stopped**, before any assertion runs, so what the assertions exercise can
only be the local vault. That is what makes `network = false` a claim the suite supports rather
than one the manifest merely states.

The tests sit inside the plugin's directory, so the digest the catalogue pins covers them too.
That is the point: a signed plugin arrives with the means to check itself.

## Notes

- The plugin never runs `bw login`, `bw logout` or `bw sync`, and never writes to your
  application directory. Everything it does happens on a copy that dies with the resolution.
- `bw config server` is likewise the host's business: the vault carries the server it came from.
- Bitwarden Secrets Manager (`bws`) is a different product with a different CLI and its own
  access tokens. This plugin is for the password manager (`bw`).
