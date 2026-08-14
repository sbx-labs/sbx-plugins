# `gpg-agent` — let a sandbox decrypt with a key it never holds

A **broker** plugin for [sbx](https://github.com/gigi206/ops-cli). It stands between something
sandboxed and your own `gpg-agent`, and admits only the Assuan commands you granted. Decryption
stays possible; signing as you, listing your keys, changing a passphrase and talking to a
smartcard do not.

This is the other kind of plugin in this store. Every `scheme://` here answers *where a value
comes from*; a broker answers *how a sandbox uses a host resource without holding it*. Nothing a
secret's `from` names routes to a broker — it is bound by configuration, and by the plugins that
ask for it.

## Why it exists

The [`pass://`](../pass/README.md) resolver reads a password store, which means asking the GnuPG
agent to decrypt. Until this plugin, the only way to ask was to bind the agent's socket into the
resolver's sandbox — and that socket carries **everything the agent can do**. A resolver that
needed to decrypt one file could have signed a commit, a tag, or an email as you.

With this broker in front, the same resolver gets a socket that answers `PKDECRYPT` and refuses
`PKSIGN`, and neither the agent nor `pass(1)` needs to know.

## Install and bind

```sh
sbx plugins store install sbx-plugins gpg-agent
```

Installing grants nothing. A broker only stands up where the **global** config binds it to a host
resource, which is the declaration that says which socket is being fenced:

```toml
# ~/.config/sbx/sbx.toml — global only, never a project's
[broker.gpg-agent]
socket = "$XDG_RUNTIME_DIR/gnupg/S.gpg-agent"
allow  = ["decrypt"]
```

Confirm the path with `gpgconf --list-dirs agent-socket`. On a normal Linux session it is
`/run/user/<uid>/gnupg/S.gpg-agent`; a non-default `GNUPGHOME` hashes into a `d.<hash>`
subdirectory, and `gpgconf` is the authority either way.

`sbx config show` lists what a launch would stand up, leading each line with the socket.

## The capabilities

`allow` is an **allowlist**, and an empty one still admits connection hygiene. A denylist would
admit every command a future GnuPG adds, which is the direction a fence must not fail in.

| Capability | Admits | For |
| --- | --- | --- |
| `decrypt` | `SETKEY`, `PKDECRYPT`, `HAVEKEY <keygrip>` | reading a password store; what `pass://` needs, and all it needs |
| `list` | `HAVEKEY --list`, `KEYINFO`, `LISTTRUSTED` | enumerating what the agent holds |
| `sign` | `SIGKEY`, `SETHASH`, `PKSIGN` | signing as you — deliberately separate, and rarely what a reader needs |

`HAVEKEY` sits under both, because it asks two different questions. `gpg` puts it before every
decryption, naming the keygrips the message is encrypted to; that is a yes/no about keys the caller
already named, and under `decrypt` the caller can use those keys anyway. `HAVEKEY --list`
enumerates **everything** the agent holds, which is what tells an attacker what to go after, so it
belongs to `list`. A spelling this broker does not recognise is read as the enumerating form: a
fence must not fail toward admitting.

Always admitted, under any grant: `RESET`, `BYE`, `NOP`, `CAN`, `OPTION`, `GETINFO`, `HELP` and
the `SET*` lines a pinentry prompt is built from. They carry no capability of their own, and
refusing them would break every client while fencing nothing.

Never admitted, under any grant: **`SCD`**, the smartcard passthrough. It is the widest thing an
agent can be asked for, and no capability here unlocks it. `gpg` asks once at the start of a
decryption, is refused, and carries on.

A capability nobody implements — a typo in `allow` — refuses the connection outright rather than
running under a policy that quietly means less than it says.

## A key with a passphrase

The agent stops mid-exchange to open a pinentry, and answers when the person does. `sbx`'s default
patience with a host resource is a machine's, so this manifest raises it (`host_deadline = 300`):
without that, a human taking longer than 30 seconds at the prompt loses the connection and `gpg`
reports an end of file with nothing actually wrong.

The prompt belongs to the **host** agent, not to anything sandboxed, so it appears wherever your
agent normally puts it. An agent started without a graphical session, or configured with a terminal
pinentry, has nowhere to prompt from — that is the same limitation `pass://` has without a broker.

## Inquiries

`PKDECRYPT` does not carry its own ciphertext. The agent answers `INQUIRE CIPHERTEXT`, and the
**client** then sends `D` data lines and closes with `END`. Those lines are not commands, so the
broker admits them only while an inquiry is open, and refuses a data line at any other moment.
A command sent *during* an inquiry ends the connection instead of being answered with an error:
mid-inquiry there is no error line that leaves both sides agreeing on what happens next.

## Giving it to a resolver

A resolver plugin asks for the fence by name, in its own manifest:

```toml
[sandbox]
brokers = ["gpg-agent"]
```

Both sides consent: the manifest asks, and the grant is answered only where the global
`[broker.gpg-agent]` binds it. A name nothing binds is a warning and no socket — never a fall
back to the raw agent. `sbx plugins info pass` shows the grant and whether this machine answers
it.

Where the socket lands needs no telling. GnuPG clients compute the agent's path from the uid and
the home directory (`GPG_AGENT_INFO` has named nothing since GnuPG 2.1), so the manifest declares
`at_host_path` and sbx stands the fenced socket at the address of the agent it fences. A client
that would have found the raw socket finds this one.

## What it does not protect against

- **The broker plugin is in the trusted computing base.** It sees the traffic in both directions
  in the clear. Installing one is a deliberate act, like installing a resolver.
- **The bound is the hole it replaces**, not perfection: it can never admit more than binding the
  agent's socket would have, and a badly written broker could admit as much.
- **A granted capability is a granted capability.** With `decrypt`, anything behind the fence can
  decrypt anything the agent will decrypt, for as long as it runs. What the fence removes is
  everything else, and the ability to copy the key material out.

## Tests

```sh
plugins/gpg-agent/tests/run
```

The plugin is a pure filter, so the suite drives it directly — no agent, no socket, no sandbox.
What sbx puts around it is sbx's to test. Needs `python3`; exits 77 if it is missing.
