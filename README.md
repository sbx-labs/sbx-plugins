# sbx-plugins — a signed plugin store for [sbx](https://github.com/gigi206/ops-cli)

Most plugins here are **resolvers**: each teaches sbx one URI scheme for reading a secret, so a
project names a credential by reference rather than by value. One is a **signer** and one is a
**broker**, and each answers a different question — see [Signers](#signers) and
[Brokers](#brokers) below.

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

## The resolvers

| Scheme | Reads | |
| --- | --- | --- |
| `vault://` | a field of a HashiCorp Vault KV secret | [README](plugins/vault/README.md) |
| `openbao://` | a field of an OpenBao KV secret | [README](plugins/openbao/README.md) |
| `infisical://` | a named secret from an Infisical project | [README](plugins/infisical/README.md) |
| `bitwarden://` | a field of an item in a Bitwarden vault | [README](plugins/bitwarden/README.md) |
| `pass://` | an entry of a pass(1) password store | [README](plugins/pass/README.md) |
| `keepassxc://` | an entry of a `.kdbx` file on disk | [README](plugins/keepassxc/README.md) |
| `keepassxc-browser://` | the database a running KeePassXC holds unlocked | [README](plugins/keepassxc-browser/README.md) |
| `anthropic://` | an Anthropic (Claude.ai) OAuth session it holds and refreshes host-side | [README](plugins/anthropic-oauth/README.md) |
| `nous://` | a Nous Portal OAuth session it holds and refreshes host-side | [README](plugins/nous-oauth/README.md) |
| `openai://` | an OpenAI OAuth session it holds and refreshes host-side | [README](plugins/openai-oauth/README.md) |
| `anthropic://` | an Anthropic (Claude.ai) OAuth session it holds and refreshes host-side | [README](plugins/anthropic-oauth/README.md) |

The two KeePassXC plugins answer different requirements. The file-backed one reads the `.kdbx`
itself, so whatever opens it sits on disk beside it, and resolution works unattended with no GUI
and no human. The browser one asks the running KeePassXC over its integration socket, so the
value comes out of that process's memory and nothing at rest opens the vault. Pick the second
when a human's unlock must be the only thing that releases a secret.

`nous://`, `openai://` and `anthropic://` are the odd ones out: every other resolver here *reads* a
secret someone else stores, while these **hold** an OAuth session — a refresh token on the host —
and mint a fresh access token from it. That is what lets an agent authenticate while holding
nothing reusable, but they come with a rule the others do not have: the application must be
dispossessed of its own refresh token first. These providers rotate on exchange and refuse a token
they have already seen, so two things refreshing the same account is not a race, it is a broken
login.

The engine-backed plugins above (`vault://`, `openbao://`, `infisical://`) fetch over the
network, so their grant includes it. The rest read something already on disk and run with no
network at all: `bitwarden://` included, since the `bw` CLI keeps the vault locally and your own
`bw sync` is what refreshes it. Which side a plugin falls on is the first thing its README
states, because it is the widest thing in any grant.

## Signers

| Plugin | Forms | |
| --- | --- | --- |
| `aws-sigv4` | an AWS Signature Version 4 signature over each request | [README](plugins/aws-sigv4/README.md) |

A resolver answers *where a value comes from*. A signer answers what no resolved value can: *what
does authenticating THIS request look like?* AWS SigV4 is the case that needs it — the credential
is an HMAC over the request's own method, path, query and headers, so nothing formed before the
request existed can stand in for it.

A signer is named by the credential it forms rather than by a scheme, so it has no `://` of its
own:

```toml
[secret."mon-seau.s3.eu-west-3.amazonaws.com"]
from = "pass://aws/prod#secret_access_key"
sign = "aws-sigv4"
```

The destination is one concrete host, which is what bounds a signer: it is shown the requests of
exactly the host its declaration names, and there is no spelling of a manifest that widens that.
Its manifest names every header it may set, and an answer outside that list refuses the request
rather than reaching the wire. Signers run with no network, no state directory and no host socket
at all — sbx refuses a manifest that asks for one.

## Brokers

| Broker | Fences | |
| --- | --- | --- |
| `gpg-agent` | your GnuPG agent: decryption crosses, signing and the rest do not | [README](plugins/gpg-agent/README.md) |

A broker claims no scheme, so nothing a `from` reference names routes to one. It is bound by the
**global** config, to the host resource it stands in front of, and only then does anything reach
it:

```toml
[broker.gpg-agent]
socket = "$XDG_RUNTIME_DIR/gnupg/S.gpg-agent"
allow  = ["decrypt"]
```

sbx keeps the socket, the connection to the resource, the framing, the timeouts and the decision
record; the plugin sees one message at a time and answers a verdict. So a broker plugin can never
grant more than binding that socket into the sandbox would have granted — which is what makes the
type admissible at all, and what it is for.

The `gpg-agent` broker exists because of `pass://`. Reading a password store means asking the
GnuPG agent to decrypt, and the agent's socket carries every operation the agent can perform:
signing as you, deleting keys, smartcard passthrough. The resolver now asks for the fence by
name — `brokers = ["gpg-agent"]` in its manifest — and gets a socket that decrypts and refuses
the rest. It is the one grant in this store that **takes something away**.

Both sides consent, and neither alone is enough: a manifest that asks reaches nothing unless the
global config binds that name, and a bound broker reaches no resolver that did not ask.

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
names, and a README. The manifest declares its kind and what that kind is answerable for — the
scheme a resolver claims, the headers a signer may set — plus the programs it runs and every
path, variable and socket its sandbox is granted; sbx grants nothing else. Keep the grant to
what the plugin genuinely reads — a plugin that handles a secret is exactly where a wide grant
costs the most.

Every plugin here carries `tests/run`, an executable that exercises the plugin directly, and a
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
