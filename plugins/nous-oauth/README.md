# `nous://` — hold a Nous Portal OAuth session host-side

A resolver plugin for [sbx](https://github.com/gigi206/ops-cli). It keeps a Nous Portal refresh
token **on the host** and hands sbx a fresh access token, minting a new one only when the current
one has actually expired. The plaintext never enters the agent's sandbox: sbx injects it on the
wire, in the egress proxy.

The point is not convenience. An agent that signs in for itself ends up storing a refresh token in
its own home, where anything running in the cage can read it — and a refresh token is worth far
more than an access token, since it buys new ones for as long as the session lives. With this
plugin the application holds a placeholder, and what it holds is worth nothing to whoever steals
it.

## The one rule: only this plugin may refresh

**Nous refresh tokens are single-use, and the portal revokes the whole session when it sees one
replayed.** So exactly one thing may call the refresh endpoint for a given account. If the
application still has a working refresh token, both will eventually exchange, the portal will
answer `refresh_token_reused`, and the session dies — recovery is an interactive re-login.

Neutralise the application's copy **before** its first run under this plugin. Replacing it with a
placeholder is enough; what matters is that it is not a token the portal will accept.

## Requirements

- `curl` and `jq` **on your `PATH`**. Wherever they come from — a distro package,
  Homebrew, a nix profile, `~/.local/bin` — sbx finds them the same way and binds those binaries
  alone into the resolver's sandbox.
- An sbx new enough to grant a resolver writable state (`state = true` in the manifest). Without
  it the plugin refuses to run rather than silently losing every rotated token.

## Install

```sh
sbx plugins store install <store> nous-oauth
sbx plugins info nous-oauth        # check the scheme, the grant, and that curl/jq resolve
```

## Seed the session

Obtaining the *first* refresh token is an interactive device-code flow, and a resolver runs with
no stdin and no terminal — so seeding is a deliberate manual step, done once.

Sign in with the application as usual, then move its refresh token here and take it away from the
app. Its auth file holds everything needed:

```sh
STATE=~/.local/share/sbx/plugin-state/nous-oauth      # `sbx plugins info nous-oauth` names it
AUTH=<the application's auth.json>

mkdir -p "$STATE" && chmod 700 "$STATE"
jq '{refresh_token: .providers.nous.refresh_token,
     client_id:     .providers.nous.client_id,
     portal_base_url: .providers.nous.portal_base_url}' "$AUTH" > "$STATE/default.json"
chmod 600 "$STATE/default.json"
```

Then neutralise every copy the application keeps — including the ones it may hold in a credential
pool, not just the primary — and leave its recorded expiry in the future, so it uses the token it
has instead of trying to refresh it:

```sh
jq '(.. | objects | select(has("refresh_token")))
    |= (.access_token = "sbx-placeholder" | .refresh_token = "sbx-placeholder")' "$AUTH" > "$AUTH.new"
mv "$AUTH.new" "$AUTH"
```

## Use

```toml
[network]
mode  = "deny"
allow = ["{*} https://inference-api.nousresearch.com"]

[secret."inference-api.nousresearch.com"]
header = "Authorization"
type   = "bearer"
from   = ["nous://default"]
```

The application sends its placeholder, sbx strips that header and puts the real token in its
place, and the request reaches the API authenticated. Nothing reusable ever exists inside the
cage.

## Refs

```
nous://<account>
nous://default
```

The account names a session, so several can coexist: each is a separate `<account>.json` in the
plugin's state directory. It becomes a filename, so it is restricted to letters, digits, `.`, `_`
and `-`, and may not start with `.`.

## The sandbox grant

sbx runs this resolver host-side in its own bubblewrap cage, with only what the manifest
declares:

| Grant | Why |
|---|---|
| `programs = ["curl", "jq"]` | the portal call and the state document |
| `network = true` | the portal is remote |
| `state = true` | the rotated refresh token must outlive the run |

Two invocations are serialised with a lock **directory** rather than `flock(1)`: `mkdir` is atomic
everywhere and needs no binary, where every named program is one whose runtime libraries must also
exist inside the cage. A race would replay one token, which is the mistake that costs a re-login.

## What it does not do

- **It cannot sign you in.** The device-code flow needs a browser and a terminal; this runs with
  neither. Seeding is manual, once per account.
- **It does not touch the application's files.** Neutralising the app's copy is your step, above,
  and the plugin cannot verify you did it — it only reports the portal's `refresh_token_reused`
  if you did not.
- **It does not remove the token from the machine**, only from the cage. The refresh token lives
  in sbx's plugin state, owner-only, outside every sandbox.
