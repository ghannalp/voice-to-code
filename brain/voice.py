"""Audio helpers for the phone call (Phase 5) that need no SIP stack and no models, so they can be unit tested.

- `EndpointDetector`: simple energy VAD on 16-bit mono frames; says when an utterance starts and ends.
- `wav_bytes`, `float_to_pcm16`: small format helpers.
- `fix_transcript`: correction list for words whisper often gets wrong in this project, and short commands
  ("evet", "dur", "kapat") snapped to the nearest known word.
- `snap_projects`: project names heard close enough ("foto cat") written as the folder name ("fotocut").
- `stt_prompt`: the "initial prompt" that nudges whisper towards project words.
- `transcribe`: one HTTP call to a running whisper.cpp server.
"""
import array
import difflib
import io
import json
import math
import re
import urllib.request
import uuid
import wave

RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = RATE * FRAME_MS // 1000  # 320


def rms(frame):
    """RMS of a bytes object holding little-endian int16 samples."""
    a = array.array("h")
    a.frombytes(frame[: len(frame) // 2 * 2])
    if not a:
        return 0.0
    return math.sqrt(sum(x * x for x in a) / len(a))


class EndpointDetector:
    """Energy based end-of-utterance detection with an adaptive noise floor.

    Feed 20 ms frames with `push(frame)`; it returns None, "start" (speech began) or "end" (the utterance is over;
    take it with `take()`). Speech is a frame louder than both `min_level` and `ratio` x the noise floor.
    An utterance must hold `min_speech_ms` of speech; it ends after `silence_ms` of quiet, or at `max_ms`.
    """

    def __init__(self, min_level=300.0, ratio=3.0, start_frames=3, min_speech_ms=250, silence_ms=700,
                 max_ms=30000, pre_roll_ms=300, frame_ms=FRAME_MS, max_noise=None):
        self.min_level = min_level
        self.max_noise = max_noise  # cap on the noise floor, so loud echo or speech cannot raise the bar for ever
        self.ratio = ratio
        self.start_frames = start_frames
        self.min_speech = max(1, min_speech_ms // frame_ms)
        self.silence = max(1, silence_ms // frame_ms)
        self.max_frames = max(1, max_ms // frame_ms)
        self.pre_roll = max(0, pre_roll_ms // frame_ms)
        self.noise = None
        self.reset()

    def reset(self):
        self.frames = []
        self.in_speech = False
        self.loud_run = 0
        self.speech_frames = 0
        self.quiet_run = 0

    def _is_loud(self, level):
        floor = self.noise if self.noise is not None else 0.0
        return level >= self.min_level and level >= self.ratio * floor

    def push(self, frame):
        level = rms(frame)
        loud = self._is_loud(level)
        if not self.in_speech:
            # track the noise floor only outside speech; fall fast, rise slowly
            if self.noise is None:
                self.noise = level
            elif level < self.noise:
                self.noise = 0.7 * self.noise + 0.3 * level
            else:
                self.noise = 0.98 * self.noise + 0.02 * level
            if self.max_noise is not None and self.noise > self.max_noise:
                self.noise = self.max_noise
            self.frames.append(frame)
            if len(self.frames) > self.pre_roll + self.start_frames:
                self.frames.pop(0)
            self.loud_run = self.loud_run + 1 if loud else 0
            if self.loud_run >= self.start_frames:
                self.in_speech = True
                self.speech_frames = self.loud_run
                self.quiet_run = 0
                return "start"
            return None
        self.frames.append(frame)
        if loud:
            self.speech_frames += 1
            self.quiet_run = 0
        else:
            self.quiet_run += 1
        if len(self.frames) >= self.max_frames:
            return "end"
        if self.quiet_run >= self.silence:
            if self.speech_frames >= self.min_speech:
                return "end"
            self.reset()  # a click or a short noise, not an utterance
        return None

    def adopt(self, other):
        """Continue an utterance another detector has started (barge-in): take over its frames."""
        self.reset()
        self.frames = list(other.frames)
        self.in_speech = True
        self.speech_frames = max(other.speech_frames, other.loud_run)
        if other.noise is not None:  # ours may still be raised by the start of the user's last sentence
            self.noise = other.noise if self.noise is None else min(self.noise, other.noise)
        other.reset()

    def take(self):
        """The utterance's audio (bytes, int16), without most of the trailing silence; resets the detector."""
        keep = len(self.frames) - max(0, self.quiet_run - 10)  # leave 200 ms of the tail
        audio = b"".join(self.frames[:keep])
        self.reset()
        return audio


def float_to_pcm16(samples):
    """Iterable of floats in [-1, 1] → bytes of little-endian int16."""
    a = array.array("h", (int(max(-1.0, min(1.0, s)) * 32767) for s in samples))
    return a.tobytes()


def wav_bytes(pcm, rate=RATE):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


# Words whisper mishears in this project (user's real voice, 2026-12-20). Whole-word, case-insensitive.
CORRECTIONS = {
    "voyage to code": "Voice to code",
    "voyage": "Voice",
    "kitaptaki": "GitHub'daki",
    "kitapta": "GitHub'da",
    "cloud": "Claude",
    "klot": "Claude",
    "kapatabilişim": "kapatabilirsin",
}

PROMPT_WORDS = ["Claude", "Voice to code", "GitHub", "commit", "push", "PR", "Steam Deck", "proje", "limit",
                "onayla", "sesli onay", "handoff.md", "CLAUDE.md"]


def stt_prompt(projects=()):
    words = PROMPT_WORDS + [p for p in projects if p not in PROMPT_WORDS]
    return ", ".join(words) + "."


def drop_repeats(text, max_words=8):
    """Whisper can loop on a phrase ("içerisindeki X dosyasının içerisindeki X dosyasının ..."): keep it once.
    Phrases of two words or more only: Turkish doubles single words on purpose ("çok çok", "yavaş yavaş")."""
    words = text.split()
    n = 2
    while n <= max_words:
        i, changed = 0, False
        while i + 2 * n <= len(words):
            if [_lower(w) for w in words[i:i + n]] == [_lower(w) for w in words[i + n:i + 2 * n]]:
                del words[i + n:i + 2 * n]
                changed = True
            else:
                i += 1
        n = n if changed else n + 1
    return " ".join(words)


def fix_transcript(text):
    out = drop_repeats(text.strip())
    for wrong in sorted(CORRECTIONS, key=len, reverse=True):
        out = re.sub(r"(?<!\w)" + re.escape(wrong) + r"(?!\w)", CORRECTIONS[wrong], out, flags=re.IGNORECASE)
    return snap_short(out)


# Short replies the call understands. A whole utterance of at most SHORT_MAX words, each word close to one of these
# and starting with the same letter, is read as that word ("Duz." -> "Dur.", "Evat" -> "Evet").
COMMANDS = ("evet", "hayır", "dur", "sus", "tamam", "kapat", "onayla", "onaylıyorum", "görüşürüz", "teşekkürler",
            "olur", "iptal", "vazgeç", "devam", "yap", "başla")
SHORT_MAX = 3


def _lower(text):
    return text.replace("İ", "i").replace("I", "ı").lower()


def _snap_word(word):
    if word in COMMANDS:
        return word
    if len(word) < 3:
        return None
    cutoff = 0.6 if len(word) <= 3 else 0.75
    for c in difflib.get_close_matches(word, COMMANDS, n=3, cutoff=cutoff):
        if c[0] == word[0]:
            return c
    return None


def snap_short(text):
    words = re.findall(r"\w+", _lower(text))
    if not words or len(words) > SHORT_MAX or any(w.isdigit() for w in words):
        return text
    snapped = [_snap_word(w) for w in words]
    if None in snapped or snapped == words:
        return text
    out = " ".join(snapped)
    return out[0].upper() + out[1:] + "."


_ASCII = str.maketrans("çğıöşüâî", "cgiosuai")


def _key(text):
    return re.sub(r"[^a-z0-9]", "", _lower(text).translate(_ASCII))


def snap_projects(text, projects, cutoff=0.85):
    """Write a project name heard as one to three words ("berber siteleri", "foto cat") as its folder name."""
    keys = {_key(p): p for p in projects if len(_key(p)) >= 6}
    if not keys:
        return text
    spans = [m.span() for m in re.finditer(r"\w+", text)]
    out, i, last = [], 0, 0
    while i < len(spans):
        hit, hit_ratio = None, cutoff
        for n in (1, 2, 3):  # the closest span wins, so a neighbouring word is not swallowed
            if i + n > len(spans):
                break
            start, end = spans[i][0], spans[i + n - 1][1]
            key = _key(text[start:end])
            if len(key) < 6:
                continue
            for k, name in keys.items():
                if key[0] != k[0]:  # "nasıl ilan otomasyon" must not take "nasıl" along
                    continue
                r = difflib.SequenceMatcher(None, key, k).ratio()
                if r > hit_ratio or (hit is None and r == hit_ratio):
                    hit, hit_ratio = (n, start, end, name), r
        if hit:
            n, start, end, name = hit
            out.append(text[last:start] + name)
            last, i = end, i + n
        else:
            i += 1
    return "".join(out) + text[last:]


# whisper hallucinates these on silence or noise
_HALLUCINATIONS = {"altyazı m.k.", "altyazı", "izlediğiniz için teşekkürler", "abone olmayı unutmayın",
                   "teşekkürler", "[müzik]", "(müzik)", "müzik"}


def is_noise(text):
    t = re.sub(r"[^\w\s\[\]()]", "", text.strip().lower()).strip()
    return not t or t in _HALLUCINATIONS or text.strip().lower() in _HALLUCINATIONS


def transcribe(pcm, url="http://127.0.0.1:8178/inference", timeout=30, prompt=None):
    """Send int16 16 kHz mono audio to whisper.cpp's server; returns the text (stripped)."""
    boundary = uuid.uuid4().hex
    parts = []

    def field(name, value):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())

    field("response_format", "json")
    field("temperature", "0.0")
    if prompt:
        field("prompt", prompt)
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
                 f"Content-Type: audio/wav\r\n\r\n".encode() + wav_bytes(pcm) + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(url, data=b"".join(parts), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        obj = json.loads(r.read().decode("utf-8"))
    return " ".join(str(obj.get("text", "")).split())
