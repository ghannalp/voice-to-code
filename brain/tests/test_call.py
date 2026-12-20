"""Tests for the non-audio parts of the phone call loop (no SIP stack, no models)."""
import array
import math
import os
import queue
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import call  # noqa: E402
import voice  # noqa: E402

N = voice.FRAME_SAMPLES


def tone(amp, frames=1):
    out = []
    for _ in range(frames):
        a = array.array("h", (int(amp * math.sin(2 * math.pi * 300 * i / voice.RATE)) for i in range(N)))
        out.append(a.tobytes())
    return out


def silence(frames=1, level=0):
    return tone(level, frames) if level else [b"\0" * (N * 2)] * frames


class DetectorTests(unittest.TestCase):
    def run_frames(self, det, frames):
        events = []
        for f in frames:
            ev = det.push(f)
            if ev:
                events.append(ev)
            if ev == "end":
                self.taken = det.take()
        return events

    def test_utterance_start_and_end(self):
        det = voice.EndpointDetector()
        frames = silence(25, 50) + tone(5000, 40) + silence(40, 50)
        self.assertEqual(self.run_frames(det, frames), ["start", "end"])
        pcm = self.taken
        secs = len(pcm) / 2 / voice.RATE
        self.assertTrue(0.8 < secs < 1.6, secs)  # 0.8 s speech + pre-roll + a short tail

    def test_short_click_is_not_an_utterance(self):
        det = voice.EndpointDetector()
        frames = silence(25, 50) + tone(5000, 4) + silence(60, 50)
        self.assertEqual(self.run_frames(det, frames), ["start"])
        self.assertFalse(det.in_speech)

    def test_steady_noise_is_not_speech(self):
        det = voice.EndpointDetector()
        self.assertEqual(self.run_frames(det, silence(200, 1500)), [])

    def test_max_length_ends_utterance(self):
        det = voice.EndpointDetector(max_ms=1000)
        self.assertEqual(self.run_frames(det, silence(10, 50) + tone(5000, 80))[:2], ["start", "end"])


class HelperTests(unittest.TestCase):
    def test_fix_transcript(self):
        self.assertEqual(voice.fix_transcript("Kitaptaki son commit ne?"), "GitHub'daki son commit ne?")
        self.assertEqual(voice.fix_transcript("voyage to code ne durumda"), "Voice to code ne durumda")
        self.assertEqual(voice.fix_transcript("kitaplık"), "kitaplık")  # whole words only

    def test_noise(self):
        self.assertTrue(voice.is_noise(""))
        self.assertTrue(voice.is_noise(" Altyazı M.K. "))
        self.assertFalse(voice.is_noise("Proje ne durumda?"))

    def test_pcm_and_wav(self):
        pcm = voice.float_to_pcm16([0.0, 1.0, -1.0, 2.0])
        self.assertEqual(array.array("h", pcm).tolist(), [0, 32767, -32767, 32767])
        wav = voice.wav_bytes(pcm)
        self.assertTrue(wav.startswith(b"RIFF") and wav.endswith(pcm))

    def test_prompt(self):
        p = voice.stt_prompt(["voice-to-code", "Claude"])
        self.assertIn("voice-to-code", p)
        self.assertEqual(p.count("Claude"), 1)


class PlaybackTests(unittest.TestCase):
    def test_read_pads_with_silence(self):
        pb = call.Playback()
        pb.write(b"\1\1")
        self.assertEqual(pb.read(4), b"\1\1\0\0")
        self.assertEqual(pb.read(2), b"\0\0")
        self.assertIsNotNone(pb.first_pull)
        self.assertTrue(pb.busy())
        self.assertFalse(pb.busy(tail=0))


class FakeLine:
    """Pulls playback audio like the SIP media clock would, and records what was played."""

    def __init__(self, playback):
        self.playback = playback
        self.played = bytearray()
        self.stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.stop.is_set():
            chunk = self.playback.read(N * 2)
            if chunk.strip(b"\0"):
                self.played += chunk.rstrip(b"\0")
            time.sleep(0.001)


class ConversationTests(unittest.TestCase):
    def make(self, replies, heard=("Proje ne durumda?",), **kw):
        frames = queue.Queue()
        pb = call.Playback()
        line = FakeLine(pb)
        self.addCleanup(line.stop.set)
        heard = list(heard)
        replies = list(replies)
        asked = []
        hung = threading.Event()

        def stt(pcm):
            return heard.pop(0) if heard else ""

        def brain(text, cid):
            asked.append((text, cid))
            return replies.pop(0)

        def tts(sentence):
            yield sentence.encode("utf-8") + b"|"

        conv = call.Conversation(frames, pb, stt, brain, tts, hangup=hung.set, filler_after=0, **kw)
        return conv, frames, line, asked, hung

    def speak_into(self, conv, frames):
        # wait for the greeting to finish, then say one utterance
        deadline = time.monotonic() + 5
        while conv.playback.busy() and time.monotonic() < deadline:
            time.sleep(0.02)
        for f in silence(20, 50) + tone(5000, 30) + silence(45, 50):
            frames.put(f)

    def test_greets_answers_and_hangs_up_on_end(self):
        conv, frames, line, asked, hung = self.make(
            [{"reply": "İyi gidiyor. Başka bir şey var mı?", "conversation_id": "c1", "kind": "project_question",
              "end": False},
             {"reply": "Görüşürüz.", "conversation_id": "c1", "kind": "end", "end": True}],
            heard=("Proje ne durumda?", "Hayır teşekkürler"))
        conv.start()
        self.speak_into(conv, frames)
        deadline = time.monotonic() + 5
        while len(asked) < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.speak_into(conv, frames)
        self.assertTrue(hung.wait(10), "should hang up after the closing reply")
        conv.join(2)
        played = bytes(line.played).decode("utf-8")
        self.assertTrue(played.startswith("Merhaba, dinliyorum.|"), played)
        self.assertIn("İyi gidiyor.|Başka bir şey var mı?|", played)
        self.assertTrue(played.endswith("Görüşürüz.|"), played)
        self.assertEqual(asked, [("Proje ne durumda?", None), ("Hayır teşekkürler", "c1")])
        self.assertEqual(len(conv.turns), 2)
        self.assertIn("first_audio_ms", conv.turns[0])

    def test_noise_transcript_is_ignored(self):
        conv, frames, line, asked, hung = self.make([], heard=("",))
        conv.start()
        self.speak_into(conv, frames)
        time.sleep(1.5)
        conv.stop()
        conv.join(2)
        self.assertEqual(asked, [])
        self.assertFalse(hung.is_set())

    def test_idle_timeout_says_bye_and_hangs_up(self):
        conv, frames, line, asked, hung = self.make([], idle_timeout=0.5)
        conv.start()
        self.assertTrue(hung.wait(5))
        self.assertIn("kapatıyorum", bytes(line.played).decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
