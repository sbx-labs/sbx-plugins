# sbx-plugins — a signed store of resolver plugins for [sbx](https://github.com/gigi206/ops-cli)

Each plugin here teaches sbx one URI scheme for reading a secret. A project then names a
credential by reference rather than by value:

```toml
[secret."api.example.com"]
from   = "vault://kv/ci/tokens#github"
kind   = "http-header"
header = "Authorization"
type   = "bearer"
```

sbx resolves that reference **on the host**, in a sandbox of the plugin's own, and injects the
value on the wire. The plaintext never enters the agent's sandbox, and no plugin ever sees the
agent's files.

## The plugins

| Scheme | Reads | |
| --- | --- | --- |
| `vault://` | a field of a HashiCorp Vault KV secret | [README](plugins/vault/README.md) |
| `openbao://` | a field of an OpenBao KV secret | [README](plugins/openbao/README.md) |
| `infisical://` | a named secret from an Infisical project | [README](plugins/infisical/README.md) |
| `bitwarden://` | a field of an item in a Bitwarden vault | [README](plugins/bitwarden/README.md) |
| `pass://` | an entry of a pass(1) password store | [README](plugins/pass/README.md) |
| `keepassxc://` | an entry of a `.kdbx` file on disk | [README](plugins/keepassxc/README.md) |
| `keepassxc-browser://` | the database a running KeePassXC holds unlocked | [README](plugins/keepassxc-browser/README.md) |
| `nous://` | a Nous Portal OAuth session it holds and refreshes host-side | [README](plugins/nous-oauth/README.md) |
| `openai://` | an OpenAI OAuth session it holds and refreshes host-side | [README](plugins/openai-oauth/README.md) |

The two KeePassXC plugins answer different requirements. The file-backed one reads the `.kdbx`
itself, so whatever opens it sits on disk beside it, and resolution works unattended with no GUI
and no human. The browser one asks the running KeePassXC over its integration socket, so the
value comes out of that process's memory and nothing at rest opens the vault. Pick the second
when a human's unlock must be the only thing that releases a secret.

`nous://` and `openai://` are the odd ones out: every other plugin here *reads* a secret someone else stores,
while these **hold** an OAuth session — a refresh token on the host — and mints a fresh
access token from it. That is what lets an agent authenticate while holding nothing reusable,
but they come with a rule the others do not have: the application must be dispossessed of its own
refresh token first. Both providers rotate on exchange and refuse a token they have already seen,
so two things refreshing the same account is not a race, it is a broken login.

The engine-backed plugins above (`vault://`, `openbao://`, `infisical://`) fetch over the
network, so their grant includes it. The rest read something already on disk and run with no
network at all: `bitwarden://` included, since the `bw` CLI keeps the vault locally and your own
`bw sync` is what refreshes it. Which side a plugin falls on is the first thing its README
states, because it is the widest thing in any grant.

## Use it

```sh
sbx plugins store add --name sbx-plugins \
    --url https://github.com/sbx-labs/sbx-plugins \
    --key 9cda8348d36ae7533dd58831c2574d51b19291a8af81ecc5e20c9d61a5a715ff

sbx plugins store install sbx-plugins vault
```

`sbx plugins store list` shows what a configured store offers, `sbx plugins info <name>` shows
what an installed plugin is granted, and `sbx plugins store update sbx-plugins` re-fetches.

Read the plugin's own README before installing it. Each states what it binds into its sandbox
and what that costs — a resolver runs third-party code with access to whatever it must read to
do its job, and that grant is the thing worth reviewing.

### About that key

The value above is this store's public key, and pinning it with `--key` is the strong form:
sbx then refuses any catalogue it does not verify, including one served by whoever takes over
this repository.

Be clear about what reading it *here* proves, though: nothing on its own. Anyone able to serve
you a forged repository can serve you a forged README with a forged key in it. The pin is only
as good as the channel you learned the key through, so confirm it against a source this
repository does not control. `--trust` skips that and accepts whatever key the store ships,
which is trust-on-first-use: it protects every later fetch and not the first one. sbx flags a
store configured that way until `sbx plugins store verify` records that you compared the key
with a second source.

## What signing covers

`catalogue.toml` names every plugin and pins each one by the digest of its own subdirectory;
`catalogue.toml.sig` is a detached signature over the catalogue bytes. A consumer verifies the
signature against the key it pinned, then verifies each plugin's digest before installing it, so
changing a plugin without re-signing the catalogue is caught. The catalogue also carries a
revision, and a consumer refuses one lower than the highest it has accepted, so a stale
catalogue cannot be replayed to undo a fix.

`sbx plugins list` reports an installed plugin as MODIFIED if its tree stops matching what was
installed. Editing an installed manifest is therefore visible, and it is also futile: the next
reinstall drops the edit. When a plugin cannot reach something it needs, the answer is a
variable it already reads, not an edit — each README says which.

## Contributing a plugin

A plugin is a directory under `plugins/` holding a `plugin.toml` manifest, the executable it
names, and a README. The manifest declares the scheme it claims, the programs it runs, and every
path, variable and socket its sandbox is granted; sbx grants nothing else. Keep the grant to
what the resolver genuinely reads — a secret resolver is exactly where a wide grant costs the
most.

Every plugin here carries `tests/run`, an executable that exercises the resolver directly, and a
new one should. Keep the tests inside the plugin's directory — the digest covers them, so a
signed plugin arrives with the means to check itself — and have them exit 77 when a prerequisite
is missing, so a skipped run never reads as a pass.

Two rules the existing suites follow. **Do not reproduce sbx's sandbox**: a hand-written cage is
a second copy of what sbx builds, and it stops testing what ships as soon as it drifts. **Stand
in for the backend, not for the tool**: where a real one can be run on the loopback it is (a dev
server, a throwaway database, a temporary GnuPG home), because a faked tool would pin a plugin
against a reproduction of the very thing under test. A protocol is stood in for only when the
answers that matter cannot be arranged on demand from the real thing, and then the suite says so
rather than claiming more than it shows.

`sbx plugins store publish <dir> --key <key-file>` builds the catalogue and its signature from a
directory of plugins. It is an operator tool: the signing key is the store's identity, and it
never leaves the host that holds it.
