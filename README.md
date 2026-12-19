# Voice To Code

Talk to Claude in Turkish through Bluetooth earbuds while your phone stays in your pocket and music keeps playing.

- **Chat:** ask anything, get a short spoken answer.
- **Code:** ask how a project is going, or ask for a change. Changes land on a separate branch as a pull request,
  never directly on `main`.
- **Call-back:** when a job finishes or needs a decision, the home server calls your phone (SIP) and asks all
  pending questions in one call. Everything else arrives as a notification.

> Status: home server base set up on a Steam Deck; brain service next.

## How it works

```
Earbuds ──tap──► iPhone Shortcut ──Tailscale──► home server (Steam Deck)
                     ▲                                 │  "brain" service: chat or code?
                     │ spoken answer                   │  code jobs run Claude Code on a branch + PR
                     └─────────────────────────────────┤
   SIP call (Linphone) ◄── job done / decision needed ─┤
   Push notification   ◄── everything else ────────────┘
```

- Speech-to-text and text-to-speech run locally on the server (whisper, Piper), so calls cost nothing per minute.
- The service listens only on the Tailscale network and requires a secret token.

## Roadmap

- [ ] Network test (Tailscale on the home/campus network)
- [x] Home server base (distrobox, Claude Code, systemd user services, game-mode protection)
- [ ] Brain service (routing, job queue, branch + PR)
- [ ] iPhone Shortcut (dictation → server → spoken answer, loop)
- [ ] Spoken notifications
- [ ] Two-way phone calls (SIP + local whisper/Piper)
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

## Security

- No secrets in this repository. Keys, accounts and phone details live in `.env` (git-ignored).
- A pre-commit hook scans staged changes for secrets: `git config core.hooksPath .githooks`.
- Voice requests cannot delete, publish, pay or handle passwords; those stay on the computer.

## License

Not chosen yet.
