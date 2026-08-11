# `openai://` — hold an OpenAI OAuth session host-side

A resolver plugin for [sbx](https://github.com/gigi206/ops-cli). It keeps an OpenAI refresh
token **on the host** and hands sbx a fresh access token, minting a new one only when the current
one has actually expired. The plaintext never enters the agent's sandbox: sbx injects it on the
wire, in the egress proxy.

The point is not convenience. An agent that signs in for itself ends up storing a refresh token in
its own home, where anything running in the cage can read it — and a refresh token is worth far
more than an access token, since it buys new ones for as long as the session lives. With this
plugin the application holds a placeholder, and what it holds is worth nothing to whoever steals
it.

## The one rule: only this plugin may refresh

**OpenAI returns a new refresh token on some exchanges and refuses one it has already seen.** So
exactly one thing may refresh a given account. If the application still has a working refresh
token, both will eventually exchange, the endpoint will answer `refresh_token_reused`, and the
session dies — recovery is an interactive re-login.

Neutralise the application's copy **before** its first run under this plugin. Replacing it with a
placeholder is enough; what matters is that it is not a token the endpoint will accept.

## Requirements

- `curl` and `jq` **on your `PATH`**. Wherever they come from — a distro package,
  Homebrew, a nix profile, `~/.local/bin` — sbx finds them the same way and binds those binaries
  alone into the resolver's sandbox.
- An sbx new enough to grant a resolver writable state (`state = true` in the manifest). Without
  it the plugin refuses to run rather than silently losing every rotated token.

## Install

```sh
sbx plugins store install <store> openai-oauth
sbx plugins info openai-oauth        # check the scheme, the grant, and that curl/jq resolve
```

## Seed the session

Obtaining the *first* refresh token is an interactive device-code flow, and a resolver runs with
no stdin and no terminal — so seeding is a deliberate manual step, done once.

Sign in with the application as usual, then move its refresh token here and take it away from the
app. Its auth file holds everything needed:

```sh
STATE=~/.local/share/sbx/plugin-state/openai-oauth      # `sbx plugins info openai-oauth` names it
AUTH=<the application's auth.json>

mkdir -p "$STATE" && chmod 700 "$STATE"
jq '{refresh_token: .tokens.refresh_token}' "$AUTH" > "$STATE/default.json"
chmod 600 "$STATE/default.json"
```

`client_id` and `token_url` are optional: they default to the Codex CLI's public client and
`https://auth.openai.com/oauth/token`, which is what a Codex `auth.json` was issued for. A session
from another OpenAI client carries its own — put them in the state document.

Then neutralise every copy the application keeps, and leave its recorded expiry in the future, so
it uses the token it has instead of trying to refresh it:

```sh
jq '(.. | objects | select(has("refresh_token")))
    |= (.access_token = "sbx-placeholder" | .refresh_token = "sbx-placeholder")' "$AUTH" > "$AUTH.new"
mv "$AUTH.new" "$AUTH"
```

## Use

```toml
[network]
mode  = "deny"
allow = ["{*} https://chatgpt.com", "{*} https://api.openai.com"]

[secret."chatgpt.com"]
header = "Authorization"
type   = "bearer"
from   = ["openai://default"]
```

The application sends its placeholder, sbx strips that header and puts the real token in its
place, and the request reaches the API authenticated. Nothing reusable ever exists inside the
cage.

## Refs

```
openai://<account>
openai://default
```

The account names a session, so several can coexist: each is a separate `<account>.json` in the
plugin's state directory. It becomes a filename, so it is restricted to letters, digits, `.`, `_`
and `-`, and may not start with `.`.

## The sandbox grant

sbx runs this resolver host-side in its own bubblewrap cage, with only what the manifest
declares:

| Grant | Why |
|---|---|
| `programs = ["curl", "jq"]` | the token-endpoint call and the state document |
| `network = true` | the token endpoint is remote |
| `state = true` | the rotated refresh token must outlive the run |

Two invocations are serialised with a lock **directory** rather than `flock(1)`: `mkdir` is atomic
everywhere and needs no binary, where every named program is one whose runtime libraries must also
exist inside the cage. A race would replay one token, which is the mistake that costs a re-login.

## What it does not do

- **It cannot sign you in.** The device-code flow needs a browser and a terminal; this runs with
  neither. Seeding is manual, once per account.
- **It does not touch the application's files.** Neutralising the app's copy is your step, above,
  and the plugin cannot verify you did it — it only reports the endpoint's `refresh_token_reused`
  if you did not.
- **It does not remove the token from the machine**, only from the cage. The refresh token lives
  in sbx's plugin state, owner-only, outside every sandbox.
- **It cannot lift a quota.** A `429` from the token endpoint means the session is still valid and
  the limit is elsewhere; the plugin says so rather than sending you through a re-login that
  would change nothing.

## A note on WebSockets

Codex reaches its API over `wss://chatgpt.com/backend-api/codex/responses`. sbx **refuses** an
injection on a host that also carries a WebSocket, because a frame cannot be redacted — so that
handshake gets a `403` and Codex falls back to HTTPS on its own, where the injection applies. The
result works; what it costs is the WebSocket transport, not the feature.
