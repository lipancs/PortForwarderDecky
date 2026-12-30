# PortForwarder — Decky Loader Port Forwarding Plugin

[简体中文](README.md) | English

Manage TCP/UDP port forwards from the Steam Deck Quick Access Menu.
The backend is powered by [rinetd 0.73](https://github.com/samhocevar/rinetd)
and ships with a statically linked x86-64 binary, so it does not depend on
SteamOS repositories or an active SSH session.

## Features

- Add, edit, enable/disable, and delete forwarding rules
- TCP and UDP support, with a configurable UDP session timeout
- IPv4 and IPv6 listen and destination addresses
- Global master switch: rules are kept while paused and resume automatically
- Rule changes reload through `SIGHUP`, keeping existing TCP/UDP sessions alive
- Settings persist in Decky's settings directory and restore after a Decky or
  Steam Deck restart
- Bind and reload failures are shown in the UI with a "Retry start" action
- Uninstalling the plugin stops rinetd and removes config, logs, and settings

## Compatibility

- Decky Loader **v4.0.0** (latest stable as of December 2026), `api_version: 1`
- Decky Loader v4.0.1-pre1 / pre2 prereleases use the same API
- SteamOS 3.x (Arch-based, glibc, x86-64)

The frontend uses `@decky/api` 1.2 and `@decky/ui` 5.0.4 from Decky v4. The
backend follows the `api_version: 1` convention and passes all arguments by
position. The frontend does not call the legacy serverAPI.

## Installation

### Option 1: install from URL (recommended)

Open Decky Settings → Developer and use the "Install plugin from URL" option
with:

```text
https://raw.githubusercontent.com/lipancs/PortForwarderDecky/main/dist/PortForwarder.zip
```

Confirm the install and restart or reload Decky. The final URL segment must
remain `PortForwarder.zip`, because Decky uses it as the initial plugin name
and matches it against `plugin.json`.

If you build the ZIP yourself or host it elsewhere, keep the same filename.

### Option 2: install from ZIP

1. Download `dist/PortForwarder.zip` from this repository, or run
   `pnpm install && pnpm run package` to build it.
2. On the Steam Deck, open Decky Settings (the gear icon).
3. Go to Developer and choose "Install plugin from ZIP".
4. Select `PortForwarder.zip`, confirm, and restart Decky.

> The top-level directory inside the ZIP must be `PortForwarder/`, and the
> `name` field in `plugin.json` must be `PortForwarder`. Decky uses the ZIP
> filename as the initial plugin name when looking up the matching
> `plugin.json` entry.

### Option 3: local development deployment

```sh
pnpm install
pnpm run build
```

Copy the entire `decky-port-forward/` directory to Decky's plugin directory,
for example `/home/deck/homebrew/plugins/PortForwarder/`, then restart or
reload Decky. Keeping the directory name equal to `plugin.json`'s `name` is
recommended.

## Usage

1. Open the Quick Access Menu → Decky icon → **PortForwarder**.
2. Leave the master switch enabled.
3. Select "Add forwarding rule" and fill in the listen and destination fields.
4. Rules apply immediately after saving. Select an existing rule to edit,
   disable, or delete it.

Field reference:

| Field | Description |
| --- | --- |
| Protocol | TCP or UDP |
| Listen address | Local IP to bind; `0.0.0.0` means all IPv4 interfaces, `::` means all IPv6 interfaces (Linux usually also claims the IPv4 port) |
| Listen port | 1–65535. Ports below 1024 work because the backend runs as root |
| Destination address | IPv4/IPv6 address of the target device; **hostnames are not supported** |
| Destination port | 1–65535 |
| UDP timeout | Shown for UDP only; seconds before an idle session closes (default 72, maximum 86400) |

Examples:

- Forward the Deck's `25565/tcp` to LAN host `192.168.1.50:25565`:
  listen address `0.0.0.0`, listen port `25565`, destination address
  `192.168.1.50`, destination port `25565`, protocol `TCP`.
- Forward local `5353/udp` to `2001:db8::10:53`:
  listen address `::1` (or `::`), listen port `5353`, destination address
  `2001:db8::10`, destination port `53`, protocol `UDP`.

After saving a rule, rinetd's configuration is written to:

```text
~/homebrew/data/PortForwarder/rinetd.conf
```

User settings are written to:

```text
~/homebrew/settings/PortForwarder/settings.json
```

Runtime logs are written to:

```text
~/homebrew/data/PortForwarder/rinetd.log
~/homebrew/data/PortForwarder/rinetd.stderr.log
```

## Architecture

```text
Decky QAM UI (React + @decky/ui)
        │  @decky/api callable
        ▼
main.py (Plugin, api_version 1)
        │
        ▼
py_modules/rinetd_manager.py
  ├─ validate rules and detect port conflicts
  ├─ atomically write settings.json and rinetd.conf
  ├─ launch bin/rinetd -f -c <runtime>/rinetd.conf
  ├─ reload with SIGHUP and capture stderr when the process exits
  └─ lifecycle: initialize / shutdown / cleanup
```

rinetd runs in the foreground (`-f`) as a child process of Decky's asyncio
backend. Its `pidlogfile` points into the plugin runtime directory, avoiding
conflicts with a system `/run/rinetd.pid`. The child is terminated when the
plugin is unloaded or uninstalled.

### Why bundle rinetd?

SteamOS does not install rinetd by default, and its root filesystem is
read-only. This plugin therefore bundles a statically linked x86-64 rinetd
binary. At startup `rinetd_manager.py` checks `bin/rinetd` and restores mode
`0755` if ZIP extraction dropped the executable bit.

### Root privileges

`plugin.json` declares `"flags": ["root"]`, so Decky runs the backend as root.
Root is required both to bind privileged ports and to reliably supervise the
child process. If the backend is not running as root, the UI shows an explicit
error.

### Validation and safety

- Listen and destination addresses must be valid IPv4 or IPv6 literals.
  Hostnames and IPv6 addresses with zone suffixes are rejected, so arbitrary
  text cannot reach rinetd's resolver or config parser.
- Rule names are used only in config comments; control characters are
  replaced to prevent config injection.
- Enabled rules on the same protocol and listen port are rejected when their
  listen addresses overlap, including `0.0.0.0` and the dual-stack pairing of
  `::` with an IPv4 address. This prevents rinetd from failing halfway through
  binding a rule set.
- Settings and config use a temporary file followed by `os.replace`. If saving
  settings fails, in-memory state is rolled back; if writing the config fails,
  rinetd keeps its already loaded configuration.
- If rinetd cannot reload because a listen address is unavailable, the rule is
  still saved, the UI shows the rinetd stderr error, and the user can remove
  the offending rule to recover automatically.
- Known limitation: if every persisted rule is unbindable at startup, rinetd
  exits. The UI reports the error and offers "Retry start".

## Building from source

Requirements: Node.js 18+, pnpm 9+, Python 3.10+, gcc, make, and zip.

```sh
pnpm install
pnpm run build          # build dist/index.js
pnpm test               # TypeScript checks + backend tests
./scripts/build-rinetd.sh   # optional: rebuild static rinetd from source
pnpm run package        # build dist/PortForwarder.zip (rebuilds frontend too)
```

`scripts/build-rinetd.sh` verifies the SHA-256 of
`vendor/rinetd/rinetd-0.73.orig.tar.gz` before compiling the static binary.
See [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) for the bundled binary's
source, license, and build method.

## Development and debugging

```sh
pnpm run watch          # rebuild dist on frontend changes
pnpm run typecheck
pnpm run test:backend
```

The backend tests call `RinetdManager` directly and use random loopback ports
to exercise real TCP, UDP, and IPv6 forwarding plus hot reload. A mocked
`decky` module exercises the full `main.py` lifecycle. The tests do not need
root and do not modify system files or a system rinetd service.

The plugin prefers its bundled rinetd. To use a system-installed rinetd instead
(or to debug a system binary on a development machine), set this in the
environment that launches Decky:

```sh
export PORT_FORWARDER_RINETD_BIN=/usr/sbin/rinetd
```

On a Steam Deck, inspect the logs with:

```sh
tail -f ~/homebrew/logs/PortForwarder/*.log
tail -f ~/homebrew/data/PortForwarder/rinetd.stderr.log
```

### Verification scope

- Checked `plugin.json`, the `root` flag, `api_version: 1` calling conventions,
  and the `_main` / `_unload` / `_uninstall` lifecycle against Decky Loader
  v4.0.0 source.
- Automated tests launch the bundled static rinetd on Linux x86-64 and verify
  TCP, UDP, and IPv6 forwarding, connection preservation across SIGHUP reloads,
  recovery after bind failures, and settings persistence.
- Simulated Decky's ZIP extraction flow (Python's `zipfile` drops executable
  bits) and verified that the plugin restores `bin/rinetd` permissions and
  completes an end-to-end forwarded TCP connection.
- The frontend passes strict TypeScript checks and builds successfully. It has
  not yet been interactively verified inside Steam Game Mode on physical Steam
  Deck hardware. After the first install, test one loopback rule first.

## Uninstall

Uninstall the plugin from Decky Settings. The backend's `_uninstall` stops
rinetd and removes runtime config, pid file, logs, and `settings.json`. If you
delete the plugin directory manually, first check that no process is still
running:

```sh
rinetd -f -c ~/homebrew/data/PortForwarder/rinetd.conf
```

## Known limitations

- rinetd is an L4 TCP/UDP redirector. Destination addresses must be IPv4/IPv6
  literals; hostnames are not supported. Multi-connection protocols such as
  FTP are not supported.
- Per-source allow/deny rules are not exposed yet.
- The bundled binary is x86-64 only, intended for Steam Deck (x86-64 SteamOS).
- Reloading closes and reopens listening sockets. Existing connections survive,
  but new connections can be refused during the short reload window.
- Forwarded traffic is not encrypted and has no authentication.
- When establishing a new UDP session, rinetd sends one zero-length UDP packet
  to the destination (upstream uses it to simulate a connection). Services
  sensitive to empty datagrams may see that probe packet.

## License

This project is licensed under GPL-2.0-or-later; see [LICENSE](LICENSE). The
bundled rinetd binary and its source are also GPL-2.0-or-later. See
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) and
`vendor/rinetd/COPYING`.
