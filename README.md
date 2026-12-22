# Voice To Code

Talk to Claude in Turkish through Bluetooth earbuds while your phone stays in your pocket and music keeps playing.

- **Chat:** ask anything, get a short spoken answer.
- **Code:** ask how a project is going, or ask for a change. Changes land on a separate branch as a pull request,
  never directly on `main`.
- **Call-back:** when a job finishes or needs a decision, the home server calls your phone (SIP) and asks all
  pending questions in one call. Everything else arrives as a notification.

> Status: running on a Steam Deck. The iPhone Shortcut, code jobs and two-way phone calls work; security review and
> long-term real-world testing are still open.

## How it works

```
Earbuds ──tap──► iPhone Shortcut ──Tailscale──► home server (Steam Deck)
                     ▲                                 │  "brain" service: chat or code?
                     │ spoken answer                   │  code jobs run Claude Code on a branch + PR
                     └─────────────────────────────────┤
   SIP call (Linphone) ◄── job done / decision needed ─┤
   Push notification   ◄── everything else ────────────┘
```

- Speech-to-text and text-to-speech run locally on the server (whisper.cpp, EMA Lightning), so calls cost nothing per minute.
- The service listens only on the Tailscale network and requires a secret token.

## Roadmap

- [ ] Network test (Tailscale on the home/campus network)
- [x] Home server base (distrobox, Claude Code, systemd user services, game-mode protection)
- [x] Brain service (routing, job queue, branch + PR)
- [x] iPhone Shortcut (dictation → server → spoken answer, loop)
- [x] "Call me" Shortcut (one request to `/call`; the server phones you and the talk happens in the call)
- [ ] Spoken notifications
- [x] Two-way phone calls (SIP + local whisper.cpp / EMA Lightning)
- [ ] Security review
- [ ] Real-world testing

## Steam Deck setup

Files in [`deck/`](deck/):

- `tailscale-sysext/` builds Tailscale as a systemd system extension from the official static build
  (checksum-verified), so it survives SteamOS updates: `./build.sh <version>`, then on the Deck
  `sudo bash out/install.sh` and `sudo tailscale up`.
- `bin/is-gaming` tells whether a Steam game is running; `bin/run-heavy <cmd>` waits until no game is running,
  then runs the command at the lowest CPU and I/O priority.
- `bin/check-tailscale` + a user timer check Tailscale every 15 minutes and log problems.
- `setup-desktop-launcher.sh` adds a "Claude Code" icon to the desktop and taskbar (Desktop Mode) and a `~/claude` work folder.
- `install-user.sh` installs the scripts and timer for the `deck` user (no sudo).
- Claude Code runs inside an Ubuntu 24.04 distrobox; `loginctl enable-linger deck` keeps user services
  running in Game Mode and before login.

## Server services

The units in [`brain/systemd/`](brain/systemd/) go to `~/.config/systemd/user/` on the Deck. `voice-container.service`
starts the distrobox once; `brain`, `brain-worker`, `whisper-server` and `voice-call` start after it. Settings come from
`~/.config/voice-to-code/` (see [`.env.example`](.env.example)).

Tests need no packages, models or accounts: `python3 brain/tests/run_parallel.py`. GitHub runs them, and the linters, on
every pull request.

## Laptop ↔ Deck file sync

Files in [`sync/`](sync/) keep the laptop's `~/Desktop/claude` (all projects) and the Deck's
`~/Desktop/claude` identical with [Syncthing](https://syncthing.net), both ways, automatically:

- `install-syncthing.sh <binary>` installs a release binary you have verified (GPG signature + SHA-256)
  as a systemd user service: GUI on localhost only, low CPU/I/O priority, 1 GB memory cap.
- `configure-syncthing.sh <my-ip> <peer-name> <peer-id> <peer-ip> <folder>` makes Syncthing listen only on the
  Tailscale address and turns off global/local discovery, relays, NAT traversal, usage and crash reports and
  self-updates. Deleted or overwritten files are kept for 30 days in `.stversions`.
- `stignore` lists rebuildable folders that are never synced (`node_modules`, `.next`, `.venv`, …) and each
  repository's `.git/worktrees` (linked worktrees are per machine). Copy it to `<folder>/.stignore` on both sides.
- On the Deck, `/home/cihan` is a symlink to `/home/deck`, so absolute links inside the projects still resolve.

Git repositories are synced too. Background jobs on the Deck must work in their own clone or worktree
outside the synced folder, so a branch switch on one machine never changes the other's working tree.

## Security

- No secrets in this repository. Keys, accounts and phone details live in `~/.config/voice-to-code/` on the server
  (see [`.env.example`](.env.example)).
- A pre-commit hook scans staged changes for secrets: `git config core.hooksPath .githooks`.
- Voice requests cannot delete, publish, pay or handle passwords; those stay on the computer.

## License

Not chosen yet.
