# StarJar TODO

Plan for the Pi port. Do not treat the old ESP32 / Plasma sketches as the design.
Last hardware note: the Pi already has `python3-bottle`, `python3-spidev`, and a
user-site `rpi-ws281x` 5.0.0. SPI was enabled in `/boot/firmware/config.txt` and
has not been rebooted in. The strip is not on SPI. Leave that config alone
unless it gets in the way.

## What this is

A jar in the unit heritage room. It looks like an art piece. It is a CTF that
a phone can solve, with a sniffer as an alternate path for phase one.
Stage 3 is the phrase a person tells the player. There is no question file.
The source holds only a hash of that phrase.

Unplugging resets the attempt. The scoreboard does not reset.

## Hardware

- Raspberry Pi Zero W, hostname `jar`, SSH host `starjar` (`~/.ssh/config`), user `star`, key only.
- Strip is already wired: 5V, ground, and data on IO18 (GPIO 18, PWM). Not GPIO 10.
- Drive it with `rpi_ws281x` on PWM pin 18. Do not switch the design to SPI.
- Onboard analog audio uses that PWM channel. If pixels are garbage, try `dtparam=audio=off` before blaming the strip. Confirm on the bench.
- `rpi_ws281x` usually wants root or `CAP_SYS_RAWIO`. Do not run the web process as root to get that. Split a small LED helper, or grant the capability to the LED process only.
- LED count is still the old guess of 50. Make it config. Count the strip before calling the self-test done.
- External 5V is already how it is wired. Do not power the strip from the Pi's 5V pin.

## Boot mode

The trigger is association, not a named home network and not a jumper.

Operator-configured networks are NetworkManager profiles a person created from
a shell. Phase-one attempt profiles do not count. Name them `starjar-attempt-*`,
`autoconnect no`, never save them as a normal connection, and delete any
leftovers at the start of boot before the mode check.

Boot order:

1. Delete leftover `starjar-attempt-*` profiles.
2. Wait until NetworkManager has settled. Either it associated to an operator profile, or a scan shows none of those SSIDs. A short timeout is not "settled" if a configured SSID is visible and association is still in progress. Starting too early would drop a good link and enter challenge mode on the bench.
3. Associated to an operator profile: diagnostic mode.
4. Otherwise: challenge mode. No button. In the heritage room the saved bench SSID is simply not there, so this is the exhibit path.

Challenge mode may drop `wlan0`. Never touch ethernet. A USB ethernet dongle can keep SSH up during a hunt later. Not required.

## Diagnostic mode

SSH stays up. The web stage can bind on the LAN for testing. LEDs idle unless a jump says otherwise. Do not print attempt secrets to the journal or to the USB gadget serial.

Stage jump is a shell command, not a page on the LAN. A player who can see the jar must not get a stage select because diagnostic was left on.

- `jump idle` — art / status only.
- `jump phase1-dry` — Morse the phase-one phrase on the strip. Do not leave the operator network.
- `jump phase1` — real hunt. This disconnects `wlan0` and kills this SSH session unless ethernet is up. Say so before doing it.
- `jump phase2` — web stage up on the current network, Morse the phase-two code. Do not drop Wi-Fi.
- `jump phase3` — blue and yellow on the strip. The code has not been accepted. Do not drop Wi-Fi.
- `jump victory` — color cycle on the strip, the scoreboard can take a name once, no radio change.
- `jump leds` — LED self-test.

## Challenge mode

Generate the attempt in `/run/starjar` (tmpfs) only. A crash may reread that directory. A power loss must not. Do not write the SID, the phase-two code, or the hidden path to the SD card.

Phase one is an open network. No password. One random SID, 8 characters, `[A-Z0-9]`, at least one digit (hotspot and SSID validators are picky, and 8 keeps a later password possible without another migration). Morse, in a loop, while probing:

`SID IS` — pause — `<the generated SID>`

The second part is the token, not the letters S-I-D again. The pause is a word gap or longer, so the two parts do not run together. Spell it `SID`, not `SSID`. That is the puzzle text. Do not "correct" it.

Standard Morse timing. No plaintext in logs. Probe requests are the sniffer path. An open network has no handshake and no PSK to crack. Seeing the SID is the whole phase-one secret.

Phone hotspot caveat, do not silently undo the open-network choice: stock iOS and many Android hotspots refuse an open AP and demand an 8-character WPA password. A spare router or a laptop AP can host an open SID. A phone may not. Recorded so the next session does not rediscover it mid-debug.

On association, start phase two immediately and switch Morse to the phase-two code. That code is short, Morse-safe, and not the SID. A debug route must not return it.

## Phase two

Not married to Bottle. It was a stand-in for Microdot on an ESP32 with 10 MB of storage. That limit is gone. Use a current library that is easy to run with the holes explicit.

Bias: one process that can serve static files and share the in-memory attempt with the LED loop. No debug mode. No extra server-side interpreter. Pin dependencies. Avoid a stack that is heavy on a 512 MB Zero W. Stdlib or aiohttp are both acceptable. Flask or FastAPI are not worth it here. Do not keep Bottle for compatibility.

The page stays Brython. Part of the challenge is "what am I looking at?" and then noticing it is just Python in the page. Self-host `brython.js` and `brython_stdlib.js`. Do not load them from a CDN. They were gitignored for the ESP32. Stop ignoring them, vendor a pinned release, and commit the files. Recovering the old blobs from git history is fine if the version is known. Otherwise pin a current release and record the version.

The joke page is the existing "stop doing X" copypasta. The format reference is the text pattern, not an image macro: https://knowyourmeme.com/memes/stop-doing-math

Figures are Python generators in `challenge_tree/images/*.py`. The page loads them through `/get/images` and draws the SVG they return. That code is a red herring. An empty images directory must not crash the page. Do not replace the generators with raster memes. `scripts/figures.md` is what each picture is supposed to look like. `scripts/render-figures.sh` renders a gallery for that check.

Sloppy on purpose, jailed for real. Several ways through, none of them a shell:

- View source shows Brython and names a list endpoint.
- Directory listing of the challenge tree. It names `robots.txt`. It does not name the secret path.
- `robots.txt` overshares the stable paths. It does not name the secret path. No routes backup.
- `/get/*` returns a 400 and lists the valid pages, including the secret path. That list is how the path is found.
- A debug route that names the stage. In phase two it says the jar is now spelling the code. A red or green flash adds "red flashing" or "green flashing". It does not contain the code, the Morse letter, or the secret path.
- The secret path is a random 16-letter lowercase string, different each boot, kept in `/run/starjar/gate`. It accepts only the code on the LEDs. Do not put it back to `/debrief`. Do not print it.

`realpath` the file reads. Reject `..`, absolute paths, and symlinks that leave the challenge tree. An open read would expose NetworkManager profiles and `/home/star/.ssh` to whoever is on the attempt network. Wrong guesses get a taunt, not a traceback.

No PHP. No player shell, command injection, webshell, or sudo. That idea belonged to a different CTF.

After the code is accepted, the secret page asks only for the phrase a person
tells the player. A match switches the jar to victory and sends the browser to
`/scoreboard`. The source holds only its SHA-256. The page hashes the guess and
compares. There is no trivia file.

## Scoreboard

Persistent across unplug. `/scoreboard` lists who has signed. While the jar is in victory, and only then, that page also asks for a name or initials and a short message. Best-effort sanitation on both strings. That write works once per boot. The once-only gate lives with the attempt, under `/run/starjar`, not in the scoreboard file. Unplug clears the gate. Outside victory those two boxes are not on the page, and a post does not write. Stored fields are initials, message, and time. Atomic write (temp file, then rename) plus a backup, because the reset method is pulling the plug. Store the board outside the challenge tree, for example `/var/lib/starjar/scoreboard.json`. A public route may return those fields, and the opening page shows that list. The sloppy file reader must not be how it is served, and must not be able to reach it.

Attempt secrets and the scoreboard are different state. Do not put them in the same file.

## Tests

Tests are pytest, no GPIO, and they run on the laptop. LED self-test stays manual, on the Pi, via `jump leds`.

## Later

Read-only root is still worth doing before the jar lives in the heritage room. It is an image change, not a puzzle change. Not this pass.

## Order of work

1. Diagnostic jumps on the bench, including a phase-two test that does not drop SSH.
2. A real phase-one hunt only after that is boring. It will disconnect the bench Wi-Fi.

## Out of scope

- PHP, shells, or any path onto the Pi.
- CDN Brython.
- A trivia file, or a hardcoded question list.
- Persisting the SID or the phase-two code.
- Resetting the scoreboard on unplug.
- SPI as the data pin.
- Rewriting git history.
