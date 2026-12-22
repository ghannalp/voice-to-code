#!/usr/bin/env python3
"""Phone call voice loop (Phase 5, step 7): the Deck calls the user's Linphone (or answers the user's call),
greets, then per turn: user speaks → end of utterance (energy VAD) → whisper.cpp server → brain (router, same path
as POST /talk) → pronounce.for_speech → EMA Lightning → played into the call sentence by sentence.
Barge-in (step 8): while the Deck speaks, a stricter detector listens; sustained speech cuts the reply off and
becomes the next turn. A short "dur / sus / tamam" then just means "listen" (no brain call).

Usage (inside the `ubuntu` distrobox, with the TTS venv's python):
  call.py serve            keep SIP registered + models loaded; dial on request; answer calls from CALL_ALLOW
  call.py dial [uri]       ask the running service to call (default CALL_TARGET)
  call.py once [uri]       one call without the service (load, call, exit when it ends)

Config (env, or KEY=VALUE lines in ~/.config/voice-to-code/call.env; account names stay out of the repo):
CALL_USER (required), CALL_DOMAIN (sip.linphone.org), CALL_DISPLAY (Claude),
CALL_PASS_FILE (~/.config/voice-to-code/sip-pass), CALL_TARGET (required, sip:user@domain),
CALL_ALLOW (comma separated SIP users that may call in; default the target's user), CALL_STT_URL,
CALL_SOCKET ($XDG_RUNTIME_DIR/voice-call.sock), CALL_PJ_LOG (pjsip log level, default 2),
CALL_HOLD_MS (1500: wait for the rest of a sentence that trails off, 0 = off),
CALL_BARGE (1 = barge-in on, 0 = off), CALL_BARGE_LEVEL (600), CALL_BARGE_RATIO (4), CALL_BARGE_MS (160), CALL_BARGE_MAX_FLOOR (= level),
CALL_ANSWER_LEVEL (150: how quiet a yes/no said over "Onaylıyor musun?" may be),
CALL_SILENCE_MS (end of utterance after this much quiet, 700),
CALL_FILLER_MS (800: a short "Bakayım." when the brain has not answered by then, 0 = off).
The password is read from its file and never logged.
"""
import gc
import logging
import os
import queue
import signal
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pronounce  # noqa: E402
import talkflow  # noqa: E402
import voice  # noqa: E402

log = logging.getLogger("brain.call")

GREETING = "Merhaba, dinliyorum."
NOTIFY_TAIL = "Başka bir şey var mı?"
MISSED_INTRO = "Seni aramıştım."
FILLERS = ("Bakayım.", "Bir saniye.", "Hemen bakıyorum.", "Şimdi bakıyorum.")  # said in turn, not one over and over
IDLE_BYE = "Sesini duyamadım, kapatıyorum. Görüşürüz."
ERROR_REPLY = "Bir sorun oldu, tekrar söyler misin?"


_FILE_CONF = None


def _file_conf():
    """KEY=VALUE pairs from CALL_ENV_FILE (default ~/.config/voice-to-code/call.env), read once."""
    global _FILE_CONF
    if _FILE_CONF is None:
        _FILE_CONF = {}
        path = os.path.expanduser(os.environ.get("CALL_ENV_FILE", "~/.config/voice-to-code/call.env"))
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        _FILE_CONF[k.strip()] = v.strip().strip('"')
        except FileNotFoundError:
            pass
    return _FILE_CONF


def env(name, default=None):
    """Environment first, then call.env; a missing setting with no default is an error."""
    value = os.environ.get(name) or _file_conf().get(name) or default
    if value is None:
        raise SystemExit(f"{name} is not set (environment or ~/.config/voice-to-code/call.env)")
    return value


# ---------------------------------------------------------------- playback buffer (shared with the media thread)

class Playback:
    """Thread-safe queue of int16 audio that the SIP media port pulls 20 ms at a time."""

    def __init__(self):
        self._buf = bytearray()
        self._lock = threading.Lock()
        self.last_audio = 0.0  # monotonic time the last real (non-padding) audio left the buffer
        self.first_pull = None  # monotonic time the first real audio of the current turn left the buffer

    def write(self, pcm):
        with self._lock:
            self._buf += pcm

    def read(self, n):
        with self._lock:
            take = bytes(self._buf[:n])
            del self._buf[:n]
        if take:
            now = time.monotonic()
            self.last_audio = now
            if self.first_pull is None:
                self.first_pull = now
        return take + b"\0" * (n - len(take))

    def pending(self):
        with self._lock:
            return len(self._buf)

    def busy(self, tail=0.3):
        """True while audio is queued or played less than `tail` seconds ago (room echo, jitter)."""
        return self.pending() > 0 or time.monotonic() - self.last_audio < tail

    def clear(self):
        with self._lock:
            self._buf.clear()

    def drain(self, timeout=60.0):
        end = time.monotonic() + timeout
        while self.pending() and time.monotonic() < end:
            time.sleep(0.02)
        time.sleep(0.25)  # the jitter buffer on the phone still holds a little


# ---------------------------------------------------------------- speaker (TTS in the background, can be cut off)

class Speaker:
    """Synthesizes text into the playback buffer on its own thread, so the call can keep listening meanwhile.
    One synthesis at a time (the TTS model is not shared). `cut()` stops it and empties the buffer (barge-in)."""

    def __init__(self, tts, playback):
        self.tts = tts
        self.playback = playback
        self._lock = threading.Lock()
        self._thread = None
        self._cancel = threading.Event()

    def say(self, text):
        """Start speaking; returns (first_audio_event, info) where info["first"] is the monotonic time of the
        first queued audio (None if nothing was queued)."""
        self.wait()
        cancel = threading.Event()
        first = threading.Event()
        info = {"first": None}

        def work():
            try:
                for sentence in pronounce.for_speech(text):
                    for chunk in self.tts(sentence):
                        if cancel.is_set():
                            return
                        if not chunk:
                            continue
                        with self._lock:
                            if cancel.is_set():
                                return
                            self.playback.write(chunk)
                        if info["first"] is None:
                            info["first"] = time.monotonic()
                            first.set()
            except Exception:
                log.exception("tts failed")
            finally:
                first.set()

        self._cancel = cancel
        self._thread = threading.Thread(target=work, daemon=True, name="speaker")
        self._thread.start()
        return first, info

    def active(self):
        return self._thread is not None and self._thread.is_alive()

    def wait(self, timeout=None):
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)

    def cancel(self):
        """Stop synthesizing (no waiting); audio already queued still plays."""
        self._cancel.set()

    def cut(self):
        """Stop synthesizing and drop the queued audio now."""
        with self._lock:
            self._cancel.set()
            self.playback.clear()
        self.wait(2)
        self.playback.clear()


# ---------------------------------------------------------------- one conversation (no SIP, testable)

class Conversation(threading.Thread):
    """Runs the turns of one call. `frames` is a queue of 20 ms int16 frames from the caller.

    stt(pcm) -> text; brain(text, conversation_id) -> dict like router.handle_talk; tts(sentence) -> iterable of
    int16 bytes chunks; hangup() asks the SIP side to end the call. All are injected so tests can fake them.
    `barge` is the (stricter) detector that listens while the Deck speaks; None turns barge-in off.
    """

    def __init__(self, frames, playback, stt, brain, tts, hangup, greeting=GREETING, idle_timeout=90.0,
                 filler_after=None, detector=None, barge=None, hold_s=None):
        super().__init__(daemon=True, name="conversation")
        self.frames = frames
        self.playback = playback
        self.stt = stt
        self.brain = brain
        self.tts = tts
        self.speaker = Speaker(tts, playback)
        self.hangup = hangup
        self.greeting = greeting
        self.idle_timeout = idle_timeout
        self.filler_after = float(env("CALL_FILLER_MS", "800")) / 1000 if filler_after is None else filler_after
        self.fillers_said = 0
        self.heard_levels = []  # line levels since the last turn, logged at hang-up
        self.detector = detector or voice.EndpointDetector()
        self.barge = barge
        self.barged = False  # the current utterance cut the Deck off
        self.confirming = False  # the last reply asked "Onaylıyor musun?"
        self.soft = answer_detector()  # hears a quiet yes/no said over that question
        self.stopped = threading.Event()
        self.conversation_id = None
        self.turns = []  # per turn timings, for the report
        self.echo = []  # incoming levels while the Deck spoke (one list per reply), to tune barge-in
        self.announcements = queue.Queue()  # things to tell the user mid-call (a job finished)
        self.hold_s = float(env("CALL_HOLD_MS", "1500")) / 1000 if hold_s is None else hold_s
        self.held = None  # a sentence that trailed off ("... ve"), waiting for the rest
        self.held_at = 0.0

    def announce(self, text):
        """Say `text` at the next pause: not over the Deck's own speech, not while the user talks."""
        self.announcements.put(text)

    def stop(self):
        self.stopped.set()
        self.speaker.cancel()

    def speaking(self):
        return self.speaker.active() or self.playback.busy()

    def speak(self, text):
        """Speak and wait until it is synthesized (not played); returns monotonic time of the first queued audio."""
        _, info = self.speaker.say(text)
        self.speaker.wait()
        return info["first"]

    def run(self):
        try:
            self._run()
        except Exception:
            log.exception("conversation failed")
            self.hangup()

    def _run(self):
        if self.greeting:
            self.speak(self.greeting)
        last_activity = time.monotonic()
        was_speaking = False
        levels = []
        while not self.stopped.is_set():
            try:
                frame = self.frames.get(timeout=0.1)
            except queue.Empty:
                frame = None
            speaking = self.speaking() and not self.barged
            if not speaking and not self.barged and not self.detector.in_speech and not self.announcements.empty():
                self.speaker.say(self.announcements.get_nowait())
                speaking = True
            if speaking != was_speaking:
                if self.barge is not None:
                    self.barge.reset()  # keeps its noise floor
                if not speaking and self.confirming and self.soft.in_speech:
                    self.detector.adopt(self.soft)  # began over the end of the question: let it finish
                self.soft.reset()
                if not speaking and levels:
                    self._log_echo(levels)
                    levels = []
                was_speaking = speaking
            if speaking:
                self.detector.reset()
                last_activity = time.monotonic()
                if frame is not None and self.barge is not None:
                    levels.append(voice.rms(frame))
                    if self.barge.push(frame) == "start":
                        self._barge_in(levels)
                        levels = []
                        was_speaking = False
                        continue
                if frame is not None and self.confirming and self.soft.push(frame) == "end":
                    if self._quiet_answer(self.soft.take()):
                        return
                continue
            if (self.held is not None and not self.detector.in_speech
                    and time.monotonic() - self.held_at > self.hold_s):
                if self._turn(None):  # nothing more came: answer what was said
                    return
                last_activity = time.monotonic()
                continue
            if frame is None:
                if time.monotonic() - last_activity > self.idle_timeout:
                    log.info("no speech for %.0f s, hanging up", self.idle_timeout)
                    self._say_and_hang_up(IDLE_BYE)
                    return
                continue
            self.heard_levels.append(voice.rms(frame))
            ev = self.detector.push(frame)
            if ev == "start":
                last_activity = time.monotonic()
            elif ev == "end":
                barged = self.barged
                pcm = self.detector.take()
                self._end_barge()
                if self._turn(pcm, barged=barged):
                    return
                last_activity = time.monotonic()
            elif self.barged and not self.detector.in_speech:
                log.info("barge-in was only a noise")
                self._end_barge()
        self._last_words()

    def _quiet_answer(self, pcm):
        """Something was said over "Onaylıyor musun?", too quietly to cut the Deck off. Only a clear yes or no counts
        (anything else may be echo). Returns True when the call should end."""
        try:
            text = voice.fix_transcript(self.stt(pcm))
        except Exception:
            log.exception("stt failed (quiet answer)")
            return False
        if talkflow.confirm(text) is None:
            log.info("said over the question, dropped: %r", text)
            return False
        log.info("quiet answer over the question")
        self.speaker.cut()
        return self._turn(pcm, barged=True, said=text)

    def _last_words(self):
        """The user said "evet / onaylıyorum" and hung up before the pause that ends an utterance: still pass on
        a yes or no, so the job they confirmed runs. Anything else said at hang-up is dropped."""
        lv = sorted(self.heard_levels[-1500:])  # the user's line since the last turn, Deck quiet
        if lv:
            log.info("line at hang-up: %s", {"frames": len(lv), "p50": int(lv[len(lv) // 2]),
                                             "p90": int(lv[int(len(lv) * 0.9)]), "max": int(lv[-1]),
                                             "in_speech": self.detector.in_speech})
        d = self.soft if self.confirming and self.soft.in_speech else self.detector
        if not d.in_speech or d.speech_frames < d.min_speech:
            return
        pcm = d.take()
        try:
            text = voice.fix_transcript(self.stt(pcm))
        except Exception:
            log.exception("stt failed (last words)")
            return
        if talkflow.confirm(text) is None:
            log.info("said at hang-up, dropped: %r", text)
            return
        log.info("said at hang-up, passed on: %s", text)
        try:
            out = self.brain(text, self.conversation_id)
            log.info("reply after hang-up (%s): %s", (out or {}).get("kind"), (out or {}).get("reply"))
        except Exception:
            log.exception("brain failed (last words)")

    def _barge_in(self, levels):
        self.speaker.cut()
        self.barged = True
        log.info("barge-in (noise floor %.0f, last levels %s)", self.barge.noise or 0,
                 [int(x) for x in levels[-self.barge.start_frames:]])
        self.detector.adopt(self.barge)  # the main detector goes on with the utterance, pre-roll included
        if levels:
            self._log_echo(levels[:-self.barge.start_frames])

    def _end_barge(self):
        self.barged = False
        self.detector.reset()

    def _log_echo(self, levels):
        if not levels:
            return
        s = sorted(levels)
        stat = {"frames": len(s), "p50": int(s[len(s) // 2]), "p90": int(s[int(len(s) * 0.9)]), "max": int(s[-1])}
        self.echo.append(stat)
        log.info("incoming while speaking: %s", stat)

    def _flush_frames(self):
        """Drop audio that arrived while we were busy thinking."""
        try:
            while True:
                self.frames.get_nowait()
        except queue.Empty:
            pass

    def _turn(self, pcm, barged=False, said=None):
        """One user utterance (`said`: its text, when already known). Returns True when the call should end."""
        t_end = time.monotonic()
        self.heard_levels = []
        confirming, self.confirming = self.confirming, False
        t = {"speech_s": round(len(pcm or b"") / 2 / voice.RATE, 2)}
        if barged:
            t["barged"] = True
        if pcm is None:  # the held sentence, after waiting in vain for the rest
            text, self.held = self.held, None
            t = {"speech_s": 0, "held": True, "stt_ms": 0}
        else:
            try:
                raw = said if said is not None else self.stt(pcm)
                text = voice.fix_transcript(raw)
                if text != raw.strip():
                    log.info("corrected: %r -> %r", raw.strip(), text)
            except Exception:
                log.exception("stt failed")
                self.speak(ERROR_REPLY)
                return False
            t["stt_ms"] = int((time.monotonic() - t_end) * 1000)
            if voice.is_noise(text):
                log.info("ignored (noise/empty): %r", text)
                self.confirming = confirming
                return False
            log.info("heard: %s", text)
            answers = confirming and talkflow.confirm(text) is not None  # "evet" over the question is not a "hush"
            if barged and self.held is None and not answers and talkflow.is_cut_off(text, t["speech_s"]):
                self.confirming = confirming  # the question still stands
                self.speak(talkflow.HUSH_REPLY)
                self.turns.append(t)
                return False
            if self.held is not None:
                text, self.held = f"{self.held} {text}", None
            if self.hold_s and talkflow.is_unfinished(text):
                log.info("sounds unfinished, waiting %.1f s for the rest", self.hold_s)
                self.held, self.held_at = text, time.monotonic()
                return False
        out = self._ask_brain(text)
        t["brain_ms"] = int((time.monotonic() - t_end) * 1000) - t["stt_ms"]
        reply = (out or {}).get("reply") or ERROR_REPLY
        if out and out.get("conversation_id"):
            self.conversation_id = out["conversation_id"]
        log.info("reply (%s): %s", (out or {}).get("kind"), reply)
        self.confirming = bool(out and out.get("confirm"))
        self._flush_frames()  # what was heard while thinking is stale; from here on we listen for barge-in
        self.playback.first_pull = None
        t_tts = time.monotonic()
        if out and out.get("end"):
            first = self.speak(reply)
        else:
            first_ev, info = self.speaker.say(reply)  # keep listening while it plays (barge-in)
            first_ev.wait(10)
            first = info["first"]
        if first is not None:
            t["tts_first_ms"] = int((first - t_tts) * 1000)
            t["first_audio_ms"] = int((first - t_end) * 1000)
        self.turns.append(t)
        log.info("timing: %s", t)
        if out and out.get("end"):
            self.playback.drain()
            self.hangup()
            return True
        return False

    def _ask_brain(self, text):
        """Calls the brain; says a short filler if it takes long, so the line is not silent."""
        result = {}
        done = threading.Event()

        def work():
            try:
                result["out"] = self.brain(text, self.conversation_id)
            except Exception:
                log.exception("brain failed")
            finally:
                done.set()

        threading.Thread(target=work, daemon=True, name="brain").start()
        if self.filler_after and not done.wait(self.filler_after):
            log.info("filler after %.1f s", self.filler_after)
            self.speak(FILLERS[self.fillers_said % len(FILLERS)])
            self.fillers_said += 1
        while not done.wait(0.1):
            if self.stopped.is_set():
                return None
        return result.get("out")

    def _say_and_hang_up(self, text):
        self.speak(text)
        self.playback.drain()
        self.hangup()


def barge_detector():
    """The detector used while the Deck speaks, from CALL_BARGE*; None when barge-in is off."""
    if env("CALL_BARGE", "1") in ("0", "no", "off", "false"):
        return None
    ms = int(env("CALL_BARGE_MS", "160"))
    level = float(env("CALL_BARGE_LEVEL", "600"))
    return voice.EndpointDetector(min_level=level, max_noise=float(env("CALL_BARGE_MAX_FLOOR", str(level))),
                                  ratio=float(env("CALL_BARGE_RATIO", "4")),
                                  start_frames=max(1, ms // voice.FRAME_MS),
                                  silence_ms=int(env("CALL_SILENCE_MS", "700")))


def answer_detector():
    """Listens for "evet / hayır" while the Deck asks for approval. Lower than the barge-in level: what it hears is
    only used when it turns out to be a yes or a no, so echo cannot cut the Deck off. (Measured on a real call: echo
    stays under 30, a lost "onaylıyorum" peaked at 595, just below the barge-in level.)"""
    level = float(env("CALL_ANSWER_LEVEL", "150"))
    return voice.EndpointDetector(min_level=level, max_noise=level, ratio=4, min_speech_ms=200,
                                  silence_ms=int(env("CALL_SILENCE_MS", "700")))


def main_detector():
    return voice.EndpointDetector(silence_ms=int(env("CALL_SILENCE_MS", "700")))


# ---------------------------------------------------------------- models (loaded once per service)

class Models:
    def __init__(self):
        import numpy as np
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        from ema_lightning import EMA
        import router  # imported here so the brain's config is read from the service's environment

        self.np = np
        t = time.monotonic()
        self.ema = EMA(device="cpu")
        for _ in self.ema.stream("Hazırım.", sample_rate=voice.RATE):  # warm up
            pass
        log.info("EMA loaded in %.1f s", time.monotonic() - t)
        self.router = router
        self.stt_url = env("CALL_STT_URL", "http://127.0.0.1:8178/inference")
        self.projects = router.list_projects()
        self.prompt = voice.stt_prompt(self.projects)

    def tts(self, sentence):
        np = self.np
        for chunk in self.ema.stream(sentence, sample_rate=voice.RATE):
            yield (np.clip(chunk, -1.0, 1.0) * 32767).astype("<i2").tobytes()

    def stt(self, pcm):
        return voice.snap_projects(voice.transcribe(pcm, self.stt_url, prompt=self.prompt), self.projects)

    def brain(self, text, conversation_id):
        return self.router.handle_talk(text, conversation_id)


# ---------------------------------------------------------------- SIP (pjsua2)

def route_ip(probe_addr=("1.1.1.1", 53)):
    """The local address the default route uses now (no packet is sent), or None with no network."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(probe_addr)
            return s.getsockname()[0]
    except OSError:
        return None


class NetWatch:
    """Notices what silently breaks the SIP connection: a new network (WiFi, hotspot) or a wake from sleep."""

    def __init__(self, probe=route_ip, every=3.0, clock=time.monotonic, wall=time.time):
        self.probe, self.every, self.clock, self.wall = probe, every, clock, wall
        self.ip = probe()
        self.checked = clock()
        self.offset = wall() - self.checked  # grows by the time spent asleep (monotonic stops then)

    def check(self):
        """Reason to rebuild the connection, or None. Cheap to call often."""
        now = self.clock()
        if now - self.checked < self.every:
            return None
        self.checked = now
        offset = self.wall() - now
        slept = offset - self.offset > 20
        self.offset = offset
        ip = self.probe()
        old, self.ip = self.ip, ip
        if ip is None:
            return None  # no network yet: act when one comes
        if ip != old:
            return f"network changed ({'none' if old is None else 'old'} -> new)"
        if slept:
            return "woke from sleep"
        return None


class RegWatch:
    """Tells when the SIP registration is lost for good. pjsua does not always try again after a failure (seen on
    2026-12-22: woke from sleep, one 503 "Unsupported transport", then hours without a phone line)."""

    def __init__(self, again=5.0, failed=20.0, silent=660.0, clock=time.monotonic):
        self.again, self.failed, self.clock = again, failed, clock
        self.silent = silent  # without any answer; normally it is renewed every ~5 minutes
        self.good = clock()
        self.bad = None  # when the present failure began
        self.tried = False  # one new try per failure

    def result(self, ok):
        if ok:
            self.good, self.bad, self.tried = self.clock(), None, False
        elif self.bad is None:
            self.bad = self.clock()

    def check(self, online):
        """None, "rebuild" (try once more in this process) or "restart" (start afresh).
        Without a network neither would help: the waiting starts when it is back."""
        now = self.clock()
        if not online:
            self.good = now
            if self.bad is not None:
                self.bad = now
            return None
        if now - self.good >= self.silent or (self.bad is not None and now - self.bad >= self.failed):
            return "restart"
        if self.bad is not None and not self.tried and now - self.bad >= self.again:
            self.tried = True
            return "rebuild"
        return None


class Notices:
    """Job reports for the user. Phone once; if that call is not answered (missed or declined), never call
    again for them: keep every report until the user calls in, then open that call with why we called."""

    def __init__(self):
        self.dialed = []  # reports the outgoing call now ringing carries
        self.missed = []  # reports waiting for the user to call back
        self.called = False  # a call for the waiting reports already went unanswered

    def add(self, busy):
        """Called before keeping a new report (no conversation going on). True = dial now."""
        return not busy and not self.missed and not self.dialed

    def keep(self, text, dialing):
        (self.dialed if dialing else self.missed).append(text)

    def unanswered(self):
        if self.dialed:
            self.missed = self.dialed + self.missed
            self.dialed = []
            self.called = True

    def connected(self):
        """A call is up: the greeting carrying every report, or None when there is nothing to tell."""
        if self.dialed:
            parts = self.dialed + self.missed
        elif self.missed:
            parts = ([MISSED_INTRO] if self.called else []) + self.missed
        else:
            return None
        self.dialed, self.missed, self.called = [], [], False
        return " ".join(parts + [NOTIFY_TAIL])


def build_sip(models, on_idle=None):
    import pjsua2 as pj

    user = env("CALL_USER")
    domain = env("CALL_DOMAIN", "sip.linphone.org")
    target_user = env("CALL_TARGET").split(":", 1)[1].split("@")[0]
    allow = {u.strip() for u in env("CALL_ALLOW", target_user).split(",") if u.strip()}
    pass_file = os.path.expanduser(env("CALL_PASS_FILE", "~/.config/voice-to-code/sip-pass"))
    with open(pass_file, encoding="utf-8") as f:
        password = f.read().strip()

    class Port(pj.AudioMediaPort):
        """20 ms, 16 kHz mono bridge port: caller audio → frames queue; playback buffer → caller."""

        def __init__(self, phone):
            super().__init__()
            self.phone = phone
            self.nbytes = voice.FRAME_SAMPLES * 2

        def onFrameRequested(self, frame):
            phone = self.phone
            data = phone.playback.read(self.nbytes) if phone is not None else b"\0" * self.nbytes
            frame.type = pj.PJMEDIA_FRAME_TYPE_AUDIO
            frame.buf = pj.ByteVector(data)
            frame.size = len(data)

        def onFrameReceived(self, frame):
            phone = self.phone
            conv = phone.conversation if phone is not None else None
            if conv is not None and frame.type == pj.PJMEDIA_FRAME_TYPE_AUDIO:
                conv.frames.put(bytes(frame.buf))

    class Call(pj.Call):
        def __init__(self, phone, acc, call_id=pj.PJSUA_INVALID_ID):
            super().__init__(acc, call_id)
            self.phone = phone
            self.connected_at = None

        def onCallState(self, prm):
            ci = self.getInfo()
            log.info("call state: %s (%s %s)", ci.stateText, ci.lastStatusCode, ci.lastReason)
            if ci.state == pj.PJSIP_INV_STATE_CONFIRMED:
                self.connected_at = time.monotonic()
                self.phone.start_conversation()
            elif ci.state == pj.PJSIP_INV_STATE_DISCONNECTED:
                self.phone.call_ended(self)

        def onCallMediaState(self, prm):
            ci = self.getInfo()
            for i, m in enumerate(ci.media):
                if m.type == pj.PJMEDIA_TYPE_AUDIO and m.status == pj.PJSUA_CALL_MEDIA_ACTIVE:
                    am = self.getAudioMedia(i)
                    am.startTransmit(self.phone.port)
                    self.phone.port.startTransmit(am)
                    try:
                        si = self.getStreamInfo(i)
                        log.info("media: %s/%s (SRTP mandatory)", si.codecName, si.codecClockRate)
                    except Exception:
                        log.info("media active (stream info unavailable)")

    class Account(pj.Account):
        def __init__(self, phone):
            super().__init__()
            self.phone = phone

        def onRegState(self, prm):
            log.info("registration: %s %s", prm.code, prm.reason)
            self.phone.reg.result(prm.code // 100 == 2)

        def onIncomingCall(self, prm):
            call = Call(self.phone, self, prm.callId)
            ci = call.getInfo()
            who = ci.remoteUri.split("sip:", 1)[-1].split("@")[0]
            op = pj.CallOpParam()
            if who not in allow or self.phone.call is not None:
                log.warning("rejecting incoming call from %s", ci.remoteUri)
                op.statusCode = pj.PJSIP_SC_BUSY_HERE
                self.phone.ended_calls.append(call)
                call.hangup(op)
                return
            log.info("answering call from %s", ci.remoteUri)
            self.phone.call = call
            op.statusCode = pj.PJSIP_SC_OK
            call.answer(op)

    class Phone:
        def __init__(self):
            self.models = models
            self.call = None
            self.conversation = None
            self.playback = Playback()
            self.commands = queue.Queue()  # run on the pjsua main thread
            self.calls_done = 0
            self.reg = RegWatch()
            self.net = NetWatch()
            self.notices = Notices()  # job reports: one call, then wait for the user to call back
            self.ended_calls = []  # finished/rejected Call objects, freed on the pjsua thread later

            self.ep = pj.Endpoint()
            self.ep.libCreate()
            cfg = pj.EpConfig()
            cfg.uaConfig.threadCnt = 0
            cfg.uaConfig.mainThreadOnly = False
            cfg.uaConfig.userAgent = "voice-to-code"
            cfg.uaConfig.stunServer.append(env("CALL_STUN", "stun.linphone.org"))
            cfg.logConfig.level = int(env("CALL_PJ_LOG", "2"))
            cfg.logConfig.consoleLevel = cfg.logConfig.level
            cfg.logConfig.msgLogging = 0
            cfg.medConfig.clockRate = voice.RATE
            cfg.medConfig.sndClockRate = voice.RATE
            cfg.medConfig.channelCount = 1
            cfg.medConfig.ecTailLen = 0  # no echo canceller on a null device
            self.ep.libInit(cfg)
            tcfg = pj.TransportConfig()
            tcfg.port = 0
            self.ep.transportCreate(pj.PJSIP_TRANSPORT_TCP, tcfg)
            self.ep.libStart()
            self.ep.audDevManager().setNullDev()
            self._codecs()

            fmt = pj.MediaFormatAudio()
            fmt.type = pj.PJMEDIA_TYPE_AUDIO
            fmt.id = pj.PJMEDIA_FORMAT_L16
            fmt.clockRate = voice.RATE
            fmt.channelCount = 1
            fmt.bitsPerSample = 16
            fmt.frameTimeUsec = voice.FRAME_MS * 1000
            fmt.avgBps = fmt.maxBps = voice.RATE * 16
            self.port = Port(self)
            self.port.createPort("voice", fmt)

            acfg = pj.AccountConfig()
            acfg.idUri = f'"{env("CALL_DISPLAY", "Claude")}" <sip:{user}@{domain}>'
            acfg.regConfig.registrarUri = f"sip:{domain};transport=tcp"
            acfg.regConfig.retryIntervalSec = 30  # retry soon after a failure, not after 5 minutes
            acfg.sipConfig.proxies.append(f"sip:{domain};transport=tcp;lr")
            acfg.sipConfig.authCreds.append(pj.AuthCredInfo("digest", "*", user, 0, password))
            acfg.mediaConfig.srtpUse = pj.PJMEDIA_SRTP_MANDATORY
            acfg.mediaConfig.srtpSecureSignaling = 0
            acfg.natConfig.iceEnabled = False
            self.acc = Account(self)
            self.acc.create(acfg)

        def _codecs(self):
            prio = {"opus": 254, "G722": 253, "PCMU": 120, "PCMA": 110}
            for c in self.ep.codecEnum2():
                name = c.codecId.split("/")[0]
                self.ep.codecSetPriority(c.codecId, prio.get(name, 0))
            try:
                oc = self.ep.getCodecOpusConfig()
                oc.sample_rate = voice.RATE
                oc.channel_cnt = 1
                self.ep.setCodecOpusConfig(oc)
            except Exception:
                log.warning("opus config failed", exc_info=True)
            log.info("codecs: %s", [(c.codecId, c.priority) for c in self.ep.codecEnum2() if c.priority])

        # -- called from the pjsua thread
        def dial(self, uri):
            if self.call is not None:
                log.warning("already in a call")
                return
            log.info("dialing %s", uri)
            self.call = Call(self, self.acc)
            op = pj.CallOpParam(True)
            try:
                self.call.makeCall(uri, op)
            except pj.Error as e:  # e.g. no network right now: stay up and free for the next call
                log.error("could not dial: %s", e.reason)
                if self.call is not None:  # unless pjsua already reported the end of this call
                    self.call_ended(self.call)

        def hang_up_now(self):
            if self.call is not None:
                try:
                    self.call.hangup(pj.CallOpParam())
                except Exception:
                    log.debug("hangup failed", exc_info=True)

        def start_conversation(self):
            if self.conversation is not None:
                return
            self.playback.clear()
            self.conversation = Conversation(queue.Queue(maxsize=3000), self.playback, self.models.stt,
                                             self.models.brain, self.models.tts,
                                             hangup=lambda: self.commands.put(self.hang_up_now),
                                             greeting=self.notices.connected() or GREETING,
                                             detector=main_detector(), barge=barge_detector())
            self.conversation.start()

        def notify(self, text, uri):
            """A background job finished: tell the user in the call going on, or call them."""
            if self.conversation is not None:
                self.conversation.announce(text)
                return
            dial = self.notices.add(busy=self.call is not None)
            self.notices.keep(text, dialing=dial or bool(self.notices.dialed))
            if dial:
                self.dial(uri)
            else:
                log.info("notification kept until the user calls: %s", text)

        def call_ended(self, call):
            if call is not self.call:  # a rejected extra call: not ours to tear down
                self.ended_calls.append(call)
                return
            conv, self.conversation = self.conversation, None
            if conv is None:
                self.notices.unanswered()  # missed or declined: wait for the user to call back
            if conv is not None:
                conv.stop()
                if conv.turns:
                    log.info("call turns: %s", conv.turns)
            self.playback.clear()
            # keep the Python object alive: pjsua still uses it until this callback returns
            self.ended_calls.append(call)
            self.call = None
            self.calls_done += 1
            if on_idle:
                on_idle(self)

        def rebuild(self, reason):
            log.warning("%s: rebuilding the SIP connection", reason)
            try:
                self.ep.handleIpChange(pj.IpChangeParam())
            except Exception:
                log.exception("handleIpChange failed")

        def loop(self, until=None):
            """Run the pjsua event loop on this thread until `until()` is true."""
            while not (until and until()):
                self.ep.libHandleEvents(20)
                reason = self.net.check()
                if reason:
                    self.rebuild(reason)
                todo = self.reg.check(online=self.net.ip is not None) if self.call is None else None
                if todo == "rebuild":
                    self.rebuild("registration failed")
                elif todo == "restart":
                    # The transport can be dead for good: quit so systemd starts a fresh process with a new one.
                    log.error("no SIP registration, exiting for a restart")
                    logging.shutdown()
                    os._exit(1)
                try:
                    while True:
                        self.commands.get_nowait()()
                except queue.Empty:
                    pass
                if self.ended_calls and self.call is None:
                    self.ended_calls.clear()  # safe here: no pjsua callback is running

        def close(self):
            """Tear down in pjsua's order: calls, then the bridge port, then the account, then the library.
            Python must not free a pjsua2 object after libDestroy() (the port's destructor asserts then)."""
            if self.conversation is not None:
                self.conversation.stop()
            self.hang_up_now()
            self.ep.hangupAllCalls()
            end = time.monotonic() + 3
            while self.call is not None and time.monotonic() < end:
                self.ep.libHandleEvents(20)
            for _ in range(10):  # let the DISCONNECTED callback return before freeing the call
                self.ep.libHandleEvents(20)
            self.call = None
            self.ended_calls.clear()
            self.conversation = None
            self.port.phone = None  # break reference cycles so the objects die now, not at exit
            self.port = None
            self.acc.phone = None
            self.acc.shutdown()
            self.acc = None
            gc.collect()
            for _ in range(10):  # unregistration
                self.ep.libHandleEvents(20)
            self.ep.libDestroy()
            self.ep = None

    return Phone()


# ---------------------------------------------------------------- service + control socket

def socket_path():
    return env("CALL_SOCKET", os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "voice-call.sock"))


def run_command(phone, line, target):
    """One control-socket line → the answer. The work itself is queued for the pjsua thread."""
    parts = line.split()
    if parts and parts[0] == "dial":
        if phone.call is not None:
            return "busy"
        uri = parts[1] if len(parts) > 1 else target
        phone.commands.put(lambda: phone.dial(uri))
        return "ok"
    if parts and parts[0] == "notify" and len(parts) > 1:
        text = line.split(None, 1)[1][:500]
        phone.commands.put(lambda: phone.notify(text, target))
        return "ok"
    if parts and parts[0] == "reconnect":
        phone.commands.put(lambda: phone.rebuild("asked on the control socket"))
        return "ok"
    return "unknown command"


def listen_commands(phone, path):
    """Unix socket: "dial [uri]" starts a call ("busy" if there is one); "notify <text>" says text in the call going
    on or calls CALL_TARGET and opens with it (a background job finished). Only this user can reach it (0600)."""
    if os.path.exists(path):
        os.unlink(path)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    os.chmod(path, 0o600)
    srv.listen(16)  # a full queue refuses a client that has a timeout at once instead of letting it wait
    target = env("CALL_TARGET")

    def serve():
        while True:
            conn, _ = srv.accept()
            with conn:
                try:  # a client that hangs or goes away must not stop this thread
                    conn.settimeout(5)
                    line = conn.recv(1024).decode("utf-8", "replace").strip()
                    conn.sendall((run_command(phone, line, target) + "\n").encode())
                except OSError as e:
                    log.warning("control socket: %s", e)

    threading.Thread(target=serve, daemon=True, name="control").start()


def _interrupt(*_):
    raise KeyboardInterrupt  # systemd stop: leave the loop and close pjsua cleanly


def main(argv):
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cmd = argv[1] if len(argv) > 1 else "serve"
    target = argv[2] if len(argv) > 2 else env("CALL_TARGET")
    if cmd == "dial":
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(socket_path())
            s.sendall(f"dial {target}\n".encode())
            print(s.recv(100).decode().strip())
        return 0
    models = Models()
    phone = build_sip(models)
    try:
        if cmd == "once":
            time.sleep(0)  # registration happens inside the event loop
            phone.commands.put(lambda: phone.dial(target))
            phone.loop(until=lambda: phone.calls_done > 0)
        elif cmd == "serve":
            listen_commands(phone, socket_path())
            signal.signal(signal.SIGTERM, _interrupt)
            phone.loop()
        else:
            print(__doc__)
            return 2
    except KeyboardInterrupt:
        pass
    finally:
        phone.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
