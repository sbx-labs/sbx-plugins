# `pass://` — read secrets from a pass(1) password store

A resolver plugin for [sbx](https://github.com/gigi206/ops-cli). It reads an entry from a
[pass(1)](https://www.passwordstore.org/) store and hands the value to sbx, host-side. The
plaintext never enters the agent's sandbox: sbx injects it on the wire, in the egress proxy.

## Requirements

- `pass(1)` **on your `PATH`**. Wherever it comes from — a distro package, Homebrew, a nix
  profile, `~/.local/bin` — sbx finds it the same way (see [The sandbox
  grant](#the-sandbox-grant)).
- GnuPG, which `pass(1)` calls itself.
- A **gpg-agent** already running. The plugin never touches a private key: the host agent holds
  the keys and performs the decryption.
- The [`gpg-agent`](../gpg-agent/README.md) broker installed and bound in your global config.
  That is how this resolver reaches the agent: through a socket that decrypts and refuses
  everything else. See [The agent is reached through a fence, not
  held](#the-agent-is-reached-through-a-fence-not-held).

## Install

```sh
sbx plugins store install <store> pass
sbx plugins info pass                 # check the scheme, the grant, and that `pass` resolves
```

## Use it

```toml
[secret."api.github.com"]
from   = "pass://github/token"
kind   = "http-header"
header = "Authorization"
type   = "bearer"
```

The reference is `pass://<path>[#<field>]`, where the path is the one you would give
`pass show`:

| Reference | Reads |
| --- | --- |
| `pass://github/token` | the **first line** of `~/.password-store/github/token.gpg` |
| `pass://work/db/prod` | the first line of `~/.password-store/work/db/prod.gpg` |
| `pass://github/token#user` | the `user:` field of that same entry |

### Fields

A `pass` entry is conventionally the password on line one, followed by free-form `key: value`
lines:

```
s3cr3t-value
user: alice
url: https://api.example.com
```

Without a fragment the plugin returns **line one**, which is what the store is for. With one it
returns the named field, so a username, a URL or an API id living in the same entry is
addressable without needing an entry of its own:

| Reference | Returns |
| --- | --- |
| `pass://demo/site` | `s3cr3t-value` |
| `pass://demo/site#user` | `alice` |
| `pass://demo/site#url` | `https://api.example.com` |

The match is on the exact field name followed by a colon, and one separating space is dropped.
The value may contain anything else, colons included. There is no fallback: `#password` reads a
literal `password:` line and does **not** mean line one — ask for line one by leaving the
fragment off.

### On `#`

The field is split off the **last** `#`, the rule sbx's own `sops://<file>#<key>` uses. Neither
side is constrained here — an entry path is a file name and a field name is free text — so no
rule can make every reference unambiguous. The consequence: an entry whose path contains a `#`
is addressable **when a field is named** (`pass://we#ird/entry#user`), and ambiguous without one,
where the last `#` is read as the field separator. The plugin says so in that case rather than
reporting a bare "not in the store".

## What it does when something is missing

sbx distinguishes *absent* (fall through to the next source of a `from` chain) from *failed*
(abort the launch). This plugin maps them like this:

| Situation | Outcome | sbx does |
| --- | --- | --- |
| the entry decrypts | resolved | uses line one, or the named field |
| no such entry in the store | **absent** | tries the next source; prints the reason as a warning |
| the entry has no such field | **absent** | idem, and says line one is read without a fragment |
| the field is there but empty | **absent** | idem |
| no store where `PASSWORD_STORE_DIR` or `~/.password-store` points | failed | aborts, naming the path and the variable |
| no GnuPG home, and `GNUPGHOME` unset | failed | aborts, naming the variable |
| `pass` is not on sbx's `PATH` | failed | sbx aborts **before** running the plugin, naming the program |
| the agent is unreachable, or decryption is refused | failed | aborts, folding in gpg's own message |

The absent case is settled by looking for `<store>/<path>.gpg` **before** running `pass(1)`, so
a broken keyring or a missing agent can never be read as "this store does not hold that entry"
and quietly downgrade the secret to a weaker source. The plugin is therefore safe anywhere in a
chain, not only in last position:

```toml
from = ["pass://github/token", "env://GITHUB_TOKEN"]
```

## The sandbox grant

Every path is bound **read-only**, and **only if it exists**, so one manifest works across
hosts:

| Granted | Why |
| --- | --- |
| `programs = ["pass"]` | the host tool the resolver runs |
| `~/.password-store` | the encrypted store |
| `~/.gnupg` | the GnuPG home, bound whole (see below) |
| `~/.gnupg/private-keys-v1.d` (`mask_paths`) | **hidden again**: the secret keys are covered by an empty filesystem |
| `brokers = ["gpg-agent"]` | the agent, **fenced**: a socket that decrypts and refuses the rest |
| `GNUPGHOME`, `PASSWORD_STORE_DIR` (`allow_env_paths`) | passed through **and** the directory each names is bound |
| no network | the store is local; the resolver runs in an empty network namespace |

### A store, or a keyring, that is not where the manifest guessed

Set `PASSWORD_STORE_DIR` or `GNUPGHOME` and you are done. They are declared in `allow_env_paths`,
so sbx passes each variable through **and** binds the directory it names — the store can sit on
another volume, in a synced folder, anywhere, and the plugin you run stays the signed one.

This is the field's whole reason to exist. Before it, the variable was passed but the directory was
not bound, so the tool was aimed at a path the sandbox did not have and failed where it would
otherwise have worked; the only remedy was to add the path to `allow_paths` in the *installed*
`plugin.toml`, which changes the tree digest — `sbx plugins list` then reports the plugin as
MODIFIED for good, and the next reinstall drops the edit.

The value must be an **absolute** path. A relative one is dropped with a warning, and the variable
with it, because a relative bind cannot mean what it says inside a sandbox that shares no working
directory. `sbx plugins info pass` prints what each variable names right now.

`XDG_RUNTIME_DIR` is deliberately **not** passed through: GnuPG computes its socket directory
from `/run/user/<uid>` and `HOME`, never from that variable.

### The agent is reached through a fence, not held

Decrypting means asking the host `gpg-agent`, and its socket carries **everything the agent can
do**: signing as you, generating and deleting keys, changing a passphrase, smartcard passthrough.
Binding it into this sandbox — which is what this plugin used to ask for — hands all of that to a
resolver that needs one operation.

So the manifest names a broker instead:

```toml
[sandbox]
brokers = ["gpg-agent"]
```

Install the [`gpg-agent`](../gpg-agent/README.md) broker and bind it once, in the **global**
config:

```toml
[broker.gpg-agent]
socket = "$XDG_RUNTIME_DIR/gnupg/S.gpg-agent"
allow  = ["decrypt"]
```

sbx then stands a filtered socket at the address the agent's own occupies, so `pass(1)` finds
what it always looked for and `PKSIGN` is refused on the way through.

Both sides consent, and neither alone is enough: without the manifest asking, no broker reaches a
resolver; without the global binding, the grant is answered by nothing. A name nothing binds is a
warning and no socket — never a fall back to the raw agent — and `pass(1)` then fails with gpg's
own message about the agent it could not reach. `sbx plugins info pass` shows which case you are
in.

### Why `~/.gnupg` is bound whole, and what is taken back out of it

The bind covers the entire GnuPG home, because the public material the resolver needs has no
single name. A keyring is `pubring.kbx`, or `pubring.gpg` on an older setup, or `public-keys.d/`
when GnuPG runs `keyboxd`; `gpg` also reads its `.conf` files from the same directory. A list of
files would break on the layout it did not anticipate, and for a secret resolver a grant that is
too narrow fails a launch that should have worked.

What rides along with a whole directory is `private-keys-v1.d`, and that is removed again by
`mask_paths`: an empty filesystem is laid over it once every bind is in place, so inside the
sandbox the directory exists and holds nothing. The resolver never notices, because it never had
a use for reading those keys — the host `gpg-agent` holds them and performs the decryption, and
this plugin only ever talks to it through the broker above.

Be precise about what that buys. The key material cannot be **copied out** of the sandbox, which
is the capability worth removing: a stolen key is persistent, portable, and useful long after the
run ends. It does not put the keys beyond **use** — the broker admits decryption, so code in this
sandbox can ask the agent to decrypt for as long as it runs, and no grant could prevent that while
still letting `pass` work at all. What the broker removes is every *other* operation the agent
would have performed.

Two limits worth stating plainly:

- The mask names the **default** GnuPG home. A `GNUPGHOME` pointing somewhere else is bound whole
  by `allow_env_paths`, and its `private-keys-v1.d` is not masked: a mask is a fixed path in a
  signed manifest, while the variable's value is only known when the sandbox is built.
- It applies to this resolver's sandbox, which is where third-party plugin code runs. It says
  nothing about the agent's own cage.

### How `pass` is found, and the one case that needs more

The manifest names the program, not a place. sbx resolves `pass` on **its own `PATH`** — the one
your shell hands it — checks the binary (a regular file, owned by you or by root, not
world-writable, since it is executed on the plaintext path), and binds that single file into the
sandbox under a directory the cage's `PATH` leads with.

`gpg` is deliberately **not** declared. A `pass(1)` from nix carries its own gpg on an internal
`PATH`, and a distro `pass(1)` finds `/usr/bin/gpg` in the sandbox, so declaring it would turn
two working setups into a failed launch on the hosts where pass supplies its own.

There is no `/nix/store` in the grant, and that is worth a word, because a nix-installed `pass`
genuinely needs more than its own file: it is a **wrapper script** whose interpreter line and
helper calls are store paths. sbx reads exactly which store paths that program needs and binds
those, so the grant is that program's closure rather than the store. Nothing to configure, and
nothing extra granted on a host without nix, where the question is never asked.

`sbx plugins info pass` shows what `pass` resolves to, or `not on PATH` in red.

## A passphrase that is not cached

The agent runs on the host, so it is the **agent** that opens a pinentry, not the caged client:
with a graphical pinentry configured, the prompt appears on your desktop and the resolution
proceeds normally.

There is a caveat worth knowing. The caged client has a cleared environment, so it tells the
agent nothing about a display or a terminal, and the agent falls back on the environment it was
itself started with. An agent started inside a graphical session (the usual case, via systemd)
has what a graphical pinentry needs. An agent started without one, or configured with a
terminal pinentry such as `pinentry-curses`, has nowhere to prompt, and the resolution fails
closed with gpg's own message.

Keeping the key unlocked before launching, or configuring a graphical pinentry, avoids the
question entirely.

## Notes

- `HOME` inside the sandbox is a private tmpfs. `pass(1)` derives the store from it, and GnuPG
  derives the keyring **and the agent socket directory** from it, so the script restores the
  host home from the mounts the manifest bound, read out of `/proc/self/mountinfo`: sbx binds
  each granted path at its real path, so the home is identified exactly — including one outside
  `/home`, such as `/root` or a Silverblue `/var/home`.
- The entry is decrypted **once**, and the field is picked from the result in the shell. A second
  `pass show` would be a second agent round trip, and on a key needing a passphrase, a second
  prompt the resolver cannot answer.
- The resolver runs with **stdin closed** and can never prompt for anything itself. That does
  not prevent a passphrase from being entered, because the prompt belongs to the host agent
  (see above).
- Only the requested value is printed. The rest of the entry, and every other entry in the
  store, are never emitted.

## Tests

`tests/run` pins this resolver's behaviour, and it runs against the copy you installed rather
than against a checkout you would have to trust separately:

```sh
"$(sbx plugins info pass | sed -n 's/^  exec: *//p' | xargs dirname)/tests/run"
```

They need `sh`, `gpg` and `pass`, and exit 77 without running when one is missing, rather than
reporting a pass that never happened. Nothing is faked: a throwaway GnuPG home with its own
unprotected key, and a real store encrypted to it, both removed on exit. Your keyring and your
store are never read — `GNUPGHOME` and `PASSWORD_STORE_DIR` point elsewhere for the whole run.

sbx's own sandbox is deliberately not reproduced. A hand-written cage would be a second copy of
what sbx builds, and a copy that drifts stops testing what ships without ever failing. What sbx
puts around a resolver is sbx's to test; what the resolver does with a reference, a reply and a
failure is what these pin.

The tests sit inside the plugin's directory, so the digest the catalogue pins covers them too.
That is the point: a signed plugin arrives with the means to check itself.
