# Voice To Code

Talk to Claude in Turkish through Bluetooth earbuds while your phone stays in your pocket and music keeps playing.

- **Chat:** ask anything, get a short spoken answer.
- **Code:** ask how a project is going, or ask for a change. Changes land on a separate branch as a pull request,
  never directly on `main`.
- **Call-back:** when a job finishes or needs a decision, the home server calls your phone (SIP) and asks all
  pending questions in one call. Everything else arrives as a notification.

> Status: planning done, implementation not started.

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
- [ ] Home server base (distrobox, Claude Code, systemd user services, game-mode protection)
- [ ] Brain service (routing, job queue, branch + PR)
- [ ] iPhone Shortcut (dictation → server → spoken answer, loop)
- [ ] Spoken notifications
- [ ] Two-way phone calls (SIP + local whisper/Piper)
- [ ] Security review
- [ ] Real-world testing

## Security

- No secrets in this repository. Keys, accounts and phone details live in `.env` (git-ignored).
- A pre-commit hook scans staged changes for secrets: `git config core.hooksPath .githooks`.
- Voice requests cannot delete, publish, pay or handle passwords; those stay on the computer.

## License

Not chosen yet.
