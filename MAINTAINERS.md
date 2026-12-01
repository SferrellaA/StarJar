# Maintaining StarJar

How the jar is put together. Not a player guide. Constraints that look like bugs are in `AGENTS.md`. Read that before editing.

The Pi port described in the old plan is in this tree. Laptop tests are `make test` (`uv run pytest`). They do not touch GPIO.

## Processes

Two systemd units. Not cron. `deploy/install.sh` enables them. `make clean` disables and removes them. It does not remove the scoreboard or the USB gadget.

| Unit | User | Command | Job |
| --- | --- | --- | --- |
| `starjar-leds.service` | root | `python3 -m starjar.leds_serve` | PWM on GPIO 18. Colors in, pixels out. |
| `starjar.service` | `star` | `python3 -m starjar` | Web, Morse timing, radio. |

The web process is not root. The LED helper is root because `rpi_ws281x` needs it. Do not fold the helper back into the web process. The web unit sets `PYTHONNOUSERSITE=1`. The helper adds `/home/star/.local` itself so it can import the already-installed `rpi_ws281x`. Do not pip that, and do not pip aiohttp.

`/usr/local/bin/jump` is `python3 -m starjar.jump`. It talks to `/run/starjar/control.sock`. Payloads are stage names, not secrets. `jump phase1` prints a warning and deletes `/run/starjar/hold`. It disconnects `wlan0`. USB stays up. A Wi-Fi SSH session dies.

Radio changes go through `sudo -n /usr/local/sbin/starjar-radio <verb>`. Verbs: `snapshot`, `delete-attempts`, `ensure`, `up`, `joined`. The helper reads the SID from `/run/starjar/sid`. The SID is not a sudo argument, so it does not land in the sudo log. Install does not add a sudoers file. `star` already has passwordless sudo. If that is ever narrowed, this one command still has to be passwordless.

`starjar-usb-gadget.service` is already on the Pi. Install and clean do not touch it. Boot loads `g_serial` first. The NCM gadget waits for NetworkManager, so the host can see the Pi for minutes before SSH works. Exit 253 from `scripts/starjar-shell` means that.

## Layout

Checkout, copied by `scripts/starjar-install` to `/opt/starjar`:

- `starjar/` the package
- `www/` vendored Brython and the landing page
- `challenge_tree/` the jailed tree
- `config.example.toml` the shape of the config

Not copied: tests, scripts, the venv. The board runs system Python 3.13.

On the Pi:

| Path | What | Survives unplug |
| --- | --- | --- |
| `/etc/starjar/config.toml` | LED count, paths, bind address. No secrets. Install does not overwrite an existing file. | yes |
| `/run/starjar/` | Attempt. Mode `0750`, files `0600`. | no |
| `/var/lib/starjar/scoreboard.json` | Initials, message, time. Backup is the same name plus `.bak`. | yes |
| `/opt/starjar/` | The installed tree. | yes |

`/run/starjar` files:

- `sid`, `code`, `gate` — reread on restart, new only if missing
- `code_ok` — this boot accepted the phase-two code
- `signed` — this boot already wrote the scoreboard
- `hold` — bench dark. See below.
- `control.sock`, `leds.sock`

A crash may reread `/run/starjar`. A power loss must not. `starjar/secrets.py` refuses a directory that is not under `/run`.

## Boot

1. tmpfiles creates `/run/starjar` and `/var/lib/starjar`.
2. The LED helper binds its socket and paints black.
3. The service deletes leftover `starjar-attempt-*` profiles.
4. If `/run/starjar/hold` exists, mode is challenge and the stage is idle. The strip stays dark. Unplug clears the file. The jar tests touch it so `make test` does not start a hunt. `jump phase1` and `scripts/starjar-demo` remove it.
5. Otherwise wait until NetworkManager has settled. Associated to an operator profile: diagnostic, stage idle. No operator SSID in the scan: challenge, stage phase1. A short timeout is not settled while association to a visible operator SSID is still in progress (`SETTLE_S` 45, then up to `ACTIVATING_CAP_S` 180).

An operator profile is any NetworkManager profile a person created that is not named `starjar-attempt-*`. There is no home-SSID constant and no jumper. Attempt profiles are clients (`wifi.mode` infrastructure), `autoconnect no`, `ifname wlan0`. Never ethernet. `usb0` is the operator shell.

`starjar/wifi.py` still has `add_open_ap_command`. That is the old hosted-AP shape. Boot does not call it. A test checks that. Do not wire it back. The jar joins an open network a person creates. Stock phone hotspots often refuse an open AP. A spare router or another computer is the reliable way.

## Stages

`jump` is the only stage select. There is no LAN page for it.

| Command | Strip | Radio |
| --- | --- | --- |
| `idle` | dark | none |
| `phase1-dry` | spells the phase-one phrase | stays on the operator network |
| `phase1` | spells, then tries to join | disconnects `wlan0` |
| `phase2` | three greens, then the code | stays |
| `phase3` | blue, then yellow, 1.5s each | stays |
| `victory` | hue cycle, whole strip one color | stays |
| `leds` | yellow, blue, off, then back to the previous stage | stays |
| `status` | unchanged | prints stage and association, not the SID or the code |

Phase one Morse is `SID IS`, a pause of two word gaps, then the generated SID. Unit is 0.25s. Yellow is a dot, blue is a dash. The jar spells the name, then tries to join. A miss is three red flashes, then the name again. Association is three greens, then the code. Wrong code or wrong phrase is the same three reds. `/debug` may say "red flashing" or "green flashing" while that cue is current. It does not contain the code, a Morse letter, the SID, or the secret path.

The code is 4 characters from `[A-Z0-9]`, at least one digit, not the SID. The SID is 8 from the same alphabet, at least one digit. The secret path is 16 lowercase letters.

LED count, pin, and order come from config. The whole strip is painted one color. `jump leds` is the manual self-test. External 5V feeds the strip. Do not power it from the Pi's 5V pin.

## Web

aiohttp on `0.0.0.0:8080`. Access log off. A player traceback is off. `scripts/serve-local.py` is the laptop copy, on `127.0.0.1:8080`, and it does turn tracebacks on. Its SID and code are the fixture in `starjar/bench.py`, not an attempt.

Intentional holes. Do not close them, and do not add a shell:

- View source is Brython and names `/get/`.
- `/get/` lists the challenge tree. It names `robots.txt`. It does not name the secret path. The path is a route, not a file.
- `robots.txt` names the stable paths. It does not name the secret path. There is no routes backup.
- `/get/*` returns 400 and lists the valid pages, including the secret path.
- `/debug` names the stage.
- The secret path accepts only the code. It is not `/debrief`.

`starjar/jail.py` realpaths each path segment. `..`, absolute paths, and symlinks that leave the tree are rejected. Wrong guesses get a taunt, not a traceback. The scoreboard is outside that tree. The file reader must not be how it is served.

After the code is accepted, the same path asks for the phrase. `starjar/keeper.py` holds only the SHA-256. The server hashes the posted text and compares. That is not encryption. Guessing the input is an accepted path. Do not put the plaintext in the repo, the page, or on the jar.

A match sets victory and redirects to `/scoreboard`. The sign form is on that page only in victory, and only until `/run/starjar/signed` exists. A post outside victory does not write. Strings are sanitized, not promised safe. Secrets are stripped before the write. Cap is 200 lines. Write is temp file, fsync, rename, then the same for the backup. Read the backup if the main file is missing or corrupt.

The landing page shows the public list. `Accept: application/json` on `/scoreboard` returns the same fields.

Brython is 3.15.0, vendored. Hashes are in `www/brython.version`. Do not load it from a CDN. Do not gitignore it.

Figures are generators in `challenge_tree/images/*.py`. The page fetches them through `/get/images` and draws the SVG. They are a red herring. An empty images directory must not crash the page. `scripts/figures.md` is the visual spec. `scripts/render-figures.sh` renders a gallery.

## Module map

| Module | Owns |
| --- | --- |
| `service.py` | Boot, threads, Morse loop, stage jumps |
| `mode.py` | Diagnostic vs challenge. Attempt profiles do not count. |
| `nmparse.py` | `nmcli -t` text. No radio calls. |
| `radio.py` | Client `nmcli` builders and the sudo wrapper |
| `radio_main.py` | Root helper. Snapshot text says `attempt`, not the SID. |
| `wifi.py` | Delete an attempt profile. The unused AP builder lives here on purpose. |
| `secrets.py` | SID, code, gate. `/run` only. |
| `morse.py` | ITU timing and the phase-one lead |
| `leds.py` | Colors, fake strip, PWM open |
| `leds_serve.py` | Root LED socket |
| `ledpipe.py` | Web side of that socket. RGB triples, no Morse text. |
| `ipc.py` | Socket paths and the jump command list |
| `jump.py` | The shell command |
| `web.py` | Routes, including the intentional holes |
| `jail.py` | Challenge-tree reads |
| `keeper.py` | Phrase digest |
| `scoreboard.py` | Persistent board |
| `config.py` | `config.toml` |
| `bench.py` | Laptop fixture |
| `supervisor.py` | Boot helpers the tests import |

Logs go through `scrub`. Do not print the SID, the code, or the secret path. `serial-getty` on `ttyGS0` is up.

## Bench

Wired shell: `scripts/starjar-shell`. Remote command: `scripts/starjar-ssh`. Same script. Do not add another. User `star`, key `~/.ssh/starjar`, not in git. Addresses `169.254.55.1` and `10.55.0.1`.

This laptop is WSL. It cannot see the USB NIC. The script still uses Linux `ssh` when the link-local address is reachable through the Windows host, because Windows `ssh.exe` will not allocate a pty on a WSL terminal. It falls back to `ssh.exe` and `%USERPROFILE%\.ssh\starjar` only when Linux `ssh` cannot reach the jar. On Linux it configures the gadget NIC and must not add a default route.

No RTC. Set UTC with `sudo -n date -u -s` before apt. Apt sources are HTTP. With no upstream route, a localhost HTTP proxy on the Windows host plus `ssh -R` is the install path. Stop it when the install is done. Do not use Windows Internet Connection Sharing on the gadget. That rewrites the address and drops the shell.

Do not reboot unless asked. Do not join a neighbor network. Do not delete operator profiles. Do not dump NetworkManager secrets. `jump phase1` kills a Wi-Fi SSH session. Warn before running it.

`scripts/morse-visual.py` is a manual strip check. It is not a Make target.

Attempt tests use `writable_run_dir()` in `tests/conftest.py`. That directory is under `/run`. Do not point them at `/tmp`.
