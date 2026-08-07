# `keepassxc-browser://` — read secrets from the database KeePassXC holds unlocked

A resolver plugin for [sbx](https://github.com/gigi206/ops-cli). It asks the **running KeePassXC**
for a credential, over the same local socket the browser extension uses, and hands the value to
sbx host-side. The plaintext never enters the agent's sandbox: sbx injects it on the wire.

**Nothing on disk unlocks anything.** The value comes out of KeePassXC's memory, and only while a
human has the database open. Lock it and every resolution fails. That is the whole point, and it
is what the file-backed [`keepassxc://`](../keepassxc/README.md) plugin cannot offer — that one
reads the `.kdbx` itself, so it needs a key file or a password sitting next to it.

Pick this one when the vault must stay sealed at rest. Pick the file-backed one when resolution
must work unattended, with no GUI and no human.

## Requirements

- KeePassXC running, with **browser integration enabled** (*Settings → Browser Integration →
  Enable browser integration*). No browser or extension is needed — only the socket it opens.
- **PyNaCl installed for the system `python3`**: `apt install python3-nacl` (Debian/Ubuntu),
  `dnf install python3-pynacl` (Fedora). The plugin is a script; nothing is compiled.

  The word *system* is load-bearing. This resolver's shebang names `/usr/bin/python3`
  absolutely, so it runs the interpreter the read-only `/usr` bind already brings into the
  sandbox, along with its `dist-packages`. Installing PyNaCl into a Homebrew, nix or virtualenv
  python does **not** satisfy it, and a `pip install --user` only does if it targets that same
  interpreter. This is deliberate rather than an oversight, and it is why the manifest declares
  no `programs`: PyNaCl is a module bound to one specific interpreter, so electing a `python3`
  off `PATH` would pick whichever one happens to lead it and then fail on `import nacl`.

## Install and associate

```sh
sbx plugins store install <store> keepassxc-browser
```

Then associate **once**, with KeePassXC open. KeePassXC will ask you to name and approve the
connection, exactly as it does for a browser:

```sh
"$(sbx plugins info keepassxc-browser | sed -n 's/^  exec: *//p' | xargs dirname)/associate"
```

It writes `browser-identity.json` into `~/.sbx/keepass/` (create that directory first if it does
not exist). The resolver only ever *reads* that file — its sandbox is mounted read-only, so it
could not create one itself.

That stored identity is **not** a key to your vault. It names a connection KeePassXC has approved;
it is useless unless KeePassXC is running with a database unlocked. Revoke it any time in
*Settings → Browser Integration → Shared encryption keys*.

## Use it

Entries are found **by URL**, the way the browser integration finds them — so the entry must have
its URL field set.

```toml
[secret."api.github.com"]
from   = "keepassxc-browser://api.github.com"
kind   = "http-header"
header = "Authorization"
type   = "bearer"
```

The reference is `keepassxc-browser://<url>[#<login>]`:

| Reference | Reads |
| --- | --- |
| `keepassxc-browser://api.github.com` | the password of the entry whose URL matches (`https://` is assumed) |
| `keepassxc-browser://https://api.github.com/v3` | same, with the URL spelled out |
| `keepassxc-browser://api.github.com#alice` | the entry whose login is `alice`, when several match |

Only the password is returned. If several entries match and no `#login` is given, the plugin
**refuses** rather than picking one — sending the wrong identity to a real service is worse than
failing.

### What "matches" means, and why it is wider than it looks

The match is KeePassXC's, not this plugin's, and KeePassXC matches the way a browser needs to:
on the **registrable domain**, so an entry whose URL is `example.com` answers a request for
`api.example.com` — and for any other subdomain, including one that does not exist. A different
domain does not match, so this is not "anything goes", but the host in a reference is not the
precision it appears to be.

Write references accordingly. `keepassxc-browser://api.example.com` and
`keepassxc-browser://staging.example.com` name the same entry unless separate entries exist for
each, and two services under one domain that must not share a credential need either two entries
with `#login` telling them apart, or a source that addresses a secret by name rather than by
URL. This behaviour is not configurable from here: it is what the browser integration does, and
a plugin that narrowed it would stop resolving entries a browser resolves.

## Approving each access

KeePassXC can ask you to approve **every** access, entry by entry: *Settings → Browser
Integration → General → «&nbsp;Ask before accessing credentials&nbsp;»*. With it on, the first
request for a given URL opens an Allow/Deny prompt; ticking «&nbsp;remember&nbsp;» stores the
decision in the entry itself, so later resolutions are silent.

That turns this plugin into a per-secret confirmation gate: an agent launch pauses until you
decide. Denying is a **hard error** (`the request was declined in KeePassXC`), never a
fall-through — a refusal you just gave must not be worked around by the next source in the chain.

A request waits up to **90 seconds** for you, then fails closed rather than hanging a launch
forever. `SBX_KEEPASS_TIMEOUT` (seconds) changes that.

## What it does when something is missing

sbx distinguishes *absent* (fall through to the next source of a `from` chain) from *failed*
(abort the launch):

| Situation | Outcome | sbx does |
| --- | --- | --- |
| one entry matches | resolved | uses its password |
| no entry matches the URL | **absent** | tries the next source; prints the reason as a warning |
| the matching entry has an empty password | **absent** | idem |
| **the database is locked** | failed | aborts, saying to unlock it |
| several entries match, no `#login` | failed | aborts, listing the logins |
| not associated, or the association was revoked | failed | aborts, saying to run `associate` |
| KeePassXC is not running, or integration is off | failed | aborts |

A locked database is deliberately a **hard error**, never an absent: falling through would quietly
swap a credential a human just declined to unlock for whatever weaker source comes next.

## Notes

- The sandbox has no network. The socket is a **unix** socket, which does not depend on the
  network namespace, so an empty netns is no obstacle.
- KeePassXC's error text is localized; this plugin never matches on it, only on error codes.
- `SBX_KEEPASS_SOCKET` names KeePassXC's socket outright, for a packaging whose location the
  grant does not anticipate. It is declared in `allow_env_paths`, so setting it both tells the
  plugin where to look and binds that path into the sandbox. Without it the two usual locations
  are tried: the plain name under `$XDG_RUNTIME_DIR`, and the confined one a Flatpak build uses.
- `SBX_KEEPASS_DIR` puts `browser-identity.json` wherever you like: it is declared in
  `allow_env_paths`, so sbx passes the variable through **and** binds the directory it names.
  Nothing has to be added to `allow_paths`, and the plugin stays the signed one. The value must be
  an absolute path. `XDG_RUNTIME_DIR` is deliberately *not* treated this way: the grant already
  binds the one socket under it this plugin needs, and binding the whole runtime directory would
  hand the resolver every other program's sockets for nothing.

## Tests

`tests/run` pins this resolver's behaviour, and it runs against the copy you installed rather
than against a checkout you would have to trust separately:

```sh
"$(sbx plugins info keepassxc-browser | sed -n 's/^  exec: *//p' | xargs dirname)/tests/run"
```

They need `sh`, `python3` and PyNaCl for that python3 — the same requirement the plugin itself
has — and exit 77 without running otherwise, rather than reporting a pass that never happened.

KeePassXC is stood in for, and it is worth being exact about what that establishes. It does
**not** show that the plugin can talk to KeePassXC; only a running KeePassXC shows that. What it
pins is what the resolver DOES with each answer, and most of those answers cannot be arranged on
demand from a real instance: a locked database, an association it has forgotten, a prompt the
user declined, an error code nobody has named. The stand-in is written against the plugin's own
protocol module, so the two cannot disagree about the wire. Your KeePassXC is neither contacted
nor affected: the socket is one the test creates.

sbx's own sandbox is deliberately not reproduced. A hand-written cage would be a second copy of
what sbx builds, and a copy that drifts stops testing what ships without ever failing. What sbx
puts around a resolver is sbx's to test; what the resolver does with a reference, a reply and a
failure is what these pin.

The tests sit inside the plugin's directory, so the digest the catalogue pins covers them too.
That is the point: a signed plugin arrives with the means to check itself.
