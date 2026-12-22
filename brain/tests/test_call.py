"""Tests for the non-audio parts of the phone call loop (no SIP stack, no models)."""
import array
import math
import os
import queue
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import call  # noqa: E402
import callctl  # noqa: E402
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

    def test_capped_noise_floor_still_hears_speech(self):
        # loud echo for a long time must not raise the bar above level x ratio (live call 2026-12-20)
        d = voice.EndpointDetector(min_level=600, ratio=4, start_frames=8, max_noise=600)
        for f in tone(2800, 500):  # rms ~2000: under the bar, but would lift an uncapped floor to ~2000
            self.assertIsNone(d.push(f))
        self.assertLessEqual(d.noise, 600)
        events = [d.push(f) for f in tone(5000, 8)]
        self.assertEqual(events[-1], "start")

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

    def test_whisper_loops_are_cut_but_doubled_words_stay(self):
        looped = ("Hayır, voice-to-code proje dosyasının içerisindeki handoff.md dosyasının içerisindeki handoff.md "
                  "dosyasının içerisindeki handoff.md dosyası.")
        self.assertEqual(voice.fix_transcript(looped), "Hayır, voice-to-code proje dosyasının içerisindeki handoff.md dosyası.")
        for text in ("çok çok güzel oldu", "yavaş yavaş anlat", "Bir şey sorayım"):
            self.assertEqual(voice.fix_transcript(text), text)

    def test_short_commands_snap_to_known_words(self):
        self.assertEqual(voice.fix_transcript("Duz."), "Dur.")
        self.assertEqual(voice.fix_transcript("Evat"), "Evet.")
        self.assertEqual(voice.fix_transcript("Hayir."), "Hayır.")
        self.assertEqual(voice.fix_transcript("Evet."), "Evet.")  # already right: untouched
        for text in ("Ankara", "Var", "Ev", "Bu ne?", "Kapat lütfen", "evet 5", "Proje ne durumda?"):
            self.assertEqual(voice.fix_transcript(text), text)

    def test_project_names_snap_to_folder_names(self):
        projects = ["fotocut", "berber-siteleri", "berber-ab", "ilan_otomasyon", "voice-to-code", "phy_labs"]
        snap = lambda t: voice.snap_projects(t, projects)
        self.assertEqual(snap("foto cat ne durumda"), "fotocut ne durumda")
        self.assertEqual(snap("berber siteleri projesine bak"), "berber-siteleri projesine bak")
        self.assertEqual(snap("berber ab de ne var"), "berber-ab de ne var")
        self.assertEqual(snap("Bugün hava nasıl, ilan otomasyon"), "Bugün hava nasıl, ilan_otomasyon")
        for text in ("Bir şey sorayım", "Ankara'nın nüfusu kaç", "fizik labı", ""):
            self.assertEqual(snap(text), text)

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

    def __init__(self, playback, realtime=False):
        self.playback = playback
        self.realtime = realtime
        self.played = bytearray()
        self.stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.stop.is_set():
            chunk = self.playback.read(N * 2)
            if chunk.strip(b"\0"):
                self.played += chunk.rstrip(b"\0")
            time.sleep(voice.FRAME_MS / 1000 if self.realtime else 0.001)


class ConversationTests(unittest.TestCase):
    def make(self, replies, heard=("Proje ne durumda?",), brain_delay=0.0, **kw):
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
            time.sleep(brain_delay)
            return replies.pop(0)

        def tts(sentence):
            yield sentence.encode("utf-8") + b"|"

        kw.setdefault("filler_after", 0)
        conv = call.Conversation(frames, pb, stt, brain, tts, hangup=hung.set, **kw)
        self.line = line
        return conv, frames, line, asked, hung

    def speak_into(self, conv, frames):
        # wait for the greeting to start and finish, then say one utterance
        deadline = time.monotonic() + 5
        while conv.greeting and not conv.turns and not self.line.played and time.monotonic() < deadline:
            time.sleep(0.01)
        while conv.speaking() and time.monotonic() < deadline:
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
        while len(conv.turns) < 1 and time.monotonic() < deadline:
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

    def test_slow_brain_gets_a_filler_that_changes_each_time(self):
        conv, frames, line, asked, hung = self.make(
            [{"reply": "Bir.", "conversation_id": "c1", "kind": "chat"},
             {"reply": "İki.", "conversation_id": "c1", "kind": "chat"}],
            heard=("Soru bir", "Soru iki"), brain_delay=0.3, filler_after=0.05)
        conv.start()
        for n in (1, 2):
            self.speak_into(conv, frames)
            deadline = time.monotonic() + 5
            while len(conv.turns) < n and time.monotonic() < deadline:
                time.sleep(0.02)
        deadline = time.monotonic() + 5
        while conv.speaking() and time.monotonic() < deadline:
            time.sleep(0.02)
        conv.stop()
        conv.join(2)
        played = bytes(line.played).decode("utf-8")
        self.assertIn(call.FILLERS[0] + "|Bir.|", played)
        self.assertIn(call.FILLERS[1] + "|İki.|", played)

    def test_fast_brain_gets_no_filler(self):
        conv, frames, line, asked, hung = self.make([{"reply": "Tamam.", "conversation_id": "c1", "kind": "chat"}],
                                                    heard=("Selam",), filler_after=0.5)
        conv.start()
        self.speak_into(conv, frames)
        deadline = time.monotonic() + 5
        while not conv.turns and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.3)
        conv.stop()
        conv.join(2)
        played = bytes(line.played).decode("utf-8")
        self.assertIn("Tamam.|", played)
        self.assertFalse(any(f in played for f in call.FILLERS), played)

    def test_noise_transcript_is_ignored(self):
        conv, frames, line, asked, hung = self.make([], heard=("",))
        conv.start()
        self.speak_into(conv, frames)
        time.sleep(1.5)
        conv.stop()
        conv.join(2)
        self.assertEqual(asked, [])
        self.assertFalse(hung.is_set())

    def _hang_up_mid_word(self, said):
        conv, frames, line, asked, hung = self.make([{"reply": "Tamam.", "conversation_id": "c1", "kind": "chat"}],
                                                    heard=(said,))
        conv.start()
        deadline = time.monotonic() + 5
        while conv.greeting and not line.played and time.monotonic() < deadline:
            time.sleep(0.01)
        while conv.speaking() and time.monotonic() < deadline:
            time.sleep(0.02)
        for f in silence(20, 50) + tone(5000, 30):  # speech, then the line drops before the closing pause
            frames.put(f)
        while not frames.empty() and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.2)
        conv.stop()
        conv.join(5)
        return asked

    def test_yes_said_as_the_user_hangs_up_is_passed_on(self):
        # live call 2026-12-20: "onaylıyorum" + hang up, the job never ran
        self.assertEqual(self._hang_up_mid_word("Onaylıyorum."), [("Onaylıyorum.", None)])

    def test_other_words_at_hang_up_are_dropped(self):
        self.assertEqual(self._hang_up_mid_word("Bir de şunu ekle"), [])

    def test_idle_timeout_says_bye_and_hangs_up(self):
        conv, frames, line, asked, hung = self.make([], idle_timeout=0.5)
        conv.start()
        self.assertTrue(hung.wait(5))
        self.assertIn("kapatıyorum", bytes(line.played).decode("utf-8"))


class TalkOverCase(unittest.TestCase):
    """The Deck talks for ~6 s (3 sentences of 2 s, played in real time); the caller speaks over it."""

    LONG = "Birinci cümle. İkinci cümle. Üçüncü cümle."

    def make(self, heard, replies, barge=True):
        frames = queue.Queue()
        pb = call.Playback()
        line = FakeLine(pb, realtime=True)
        self.addCleanup(line.stop.set)
        heard, replies, asked = list(heard), list(replies), []

        def stt(pcm):
            return heard.pop(0) if heard else ""

        def brain(text, cid):
            asked.append(text)
            return replies.pop(0) if replies else {"reply": "Tamam.", "conversation_id": "c1", "kind": "chat"}

        def tts(sentence):
            yield b"x" * (voice.RATE * 2 * 2)  # 2 s of "audio" per sentence

        det = call.barge_detector() if barge else None
        conv = call.Conversation(frames, pb, stt, brain, tts, hangup=lambda: None, greeting=None, filler_after=0,
                                 barge=det)
        self.addCleanup(conv.stop)
        return conv, frames, line, asked

    def say(self, frames, amp=5000, n=30):
        for f in silence(10, 50) + tone(amp, n) + silence(45, 50):
            frames.put(f)

    def wait_for(self, cond, timeout=8):
        end = time.monotonic() + timeout
        while not cond() and time.monotonic() < end:
            time.sleep(0.02)
        return cond()

class AnswerOverQuestionTests(TalkOverCase):
    """A yes or no said while the Deck is still asking for approval."""

    ASK = {"reply": TalkOverCase.LONG, "conversation_id": "c1", "kind": "system_task", "confirm": True}

    def answer_over_the_question(self, said, amp):
        conv, frames, line, asked = self.make(heard=("Parlaklığı düşür", said), replies=[dict(self.ASK)])
        conv.start()
        self.say(frames)
        self.assertTrue(self.wait_for(lambda: len(line.played) > 16000))  # the question is being spoken
        self.say(frames, amp=amp)
        return conv, line, asked

    def test_yes_over_the_question_is_an_answer_not_a_hush(self):
        for said in ("Evet", "Onaylıyorum."):
            with self.subTest(said):
                conv, line, asked = self.answer_over_the_question(said, 5000)
                self.assertTrue(self.wait_for(lambda asked=asked: len(asked) == 2), asked)
                self.assertEqual(asked[1], said)

    def test_quiet_yes_over_the_question_is_heard(self):
        conv, line, asked = self.answer_over_the_question("Onaylıyorum.", 450)  # below the barge-in level
        self.assertTrue(self.wait_for(lambda: len(asked) == 2), asked)
        self.assertEqual(asked[1], "Onaylıyorum.")
        self.assertLess(len(line.played), 3 * voice.RATE * 2 * 2 * 0.8)  # and the question was cut short

    def test_quiet_noise_over_the_question_changes_nothing(self):
        conv, line, asked = self.answer_over_the_question("Onaylıyor musun?", 450)  # the Deck's own echo
        self.assertTrue(self.wait_for(lambda: not conv.speaking(), timeout=10))
        self.assertEqual(len(asked), 1)
        self.assertGreater(len(line.played), 3 * voice.RATE * 2 * 2 * 0.95)
        self.assertTrue(conv.confirming)  # still waiting for the answer

    def test_quiet_yes_that_runs_past_the_end_of_the_question(self):
        conv, frames, line, asked = self.make(heard=("Parlaklığı düşür", "Evet"), replies=[dict(self.ASK)])
        conv.start()
        self.say(frames)
        self.assertTrue(self.wait_for(lambda: len(line.played) > 5.6 * voice.RATE * 2))
        for f in silence(3, 5) + tone(450, 6):  # starts while the Deck speaks ...
            frames.put(f)
        self.assertTrue(self.wait_for(lambda: not conv.speaking()))
        for f in tone(450, 20) + silence(45, 5):  # ... and ends after it
            frames.put(f)
        self.assertTrue(self.wait_for(lambda: len(asked) == 2), asked)


class BargeInTests(TalkOverCase):
    def test_speech_cuts_the_reply_and_becomes_the_next_turn(self):
        conv, frames, line, asked = self.make(
            heard=("Uzun anlat", "Peki hava nasıl"),
            replies=[{"reply": self.LONG, "conversation_id": "c1", "kind": "chat"}])
        conv.start()
        self.say(frames)
        self.assertTrue(self.wait_for(lambda: len(line.played) > 16000))  # the long reply is playing
        self.say(frames)
        self.assertTrue(self.wait_for(lambda: len(asked) == 2), asked)
        self.assertEqual(asked, ["Uzun anlat", "Peki hava nasıl"])
        self.assertTrue(conv.turns[1].get("barged"), conv.turns)
        self.assertLess(len(line.played), 3 * voice.RATE * 2 * 2 * 0.8)  # most of the 6 s were never played
        self.assertTrue(conv.echo)

    def test_hush_stops_without_asking_the_brain(self):
        conv, frames, line, asked = self.make(
            heard=("Uzun anlat", "Dur"), replies=[{"reply": self.LONG, "conversation_id": "c1", "kind": "chat"}])
        conv.start()
        self.say(frames)
        self.assertTrue(self.wait_for(lambda: len(line.played) > 16000))
        self.say(frames)
        self.assertTrue(self.wait_for(lambda: len(conv.turns) == 2))
        self.assertEqual(asked, ["Uzun anlat"])
        self.assertTrue(conv.turns[1].get("barged"))

    def test_quiet_echo_does_not_cut_in(self):
        conv, frames, line, asked = self.make(
            heard=("Uzun anlat",), replies=[{"reply": self.LONG, "conversation_id": "c1", "kind": "chat"}])
        conv.start()
        self.say(frames)
        self.assertTrue(self.wait_for(lambda: len(line.played) > 16000))
        for f in tone(400, 100):  # echo-like: steady and below the barge-in level
            frames.put(f)
        self.assertTrue(self.wait_for(lambda: not conv.speaking(), timeout=10))
        self.assertEqual(asked, ["Uzun anlat"])
        self.assertEqual(len(conv.turns), 1)

    def test_off_means_the_reply_plays_to_the_end(self):
        conv, frames, line, asked = self.make(
            heard=("Uzun anlat", "Peki"), replies=[{"reply": self.LONG, "conversation_id": "c1", "kind": "chat"}],
            barge=False)
        conv.start()
        self.say(frames)
        self.assertTrue(self.wait_for(lambda: len(line.played) > 16000))
        self.say(frames)
        self.assertTrue(self.wait_for(lambda: not conv.speaking(), timeout=10))
        self.assertEqual(len(line.played), 3 * voice.RATE * 2 * 2)
        self.assertEqual(asked, ["Uzun anlat"])


class HushTests(unittest.TestCase):
    def test_hush(self):
        import talkflow
        for t in ("Dur", "sus", "Tamam anladım", "bir dakika", "dur bekle", "Yeter!"):
            self.assertTrue(talkflow.is_hush(t), t)
        for t in ("hava nasıl", "dur ve projeyi anlat", "", "bir"):
            self.assertFalse(talkflow.is_hush(t), t)

    def test_short_word_over_the_deck_is_a_cut_off(self):
        import talkflow
        self.assertTrue(talkflow.is_cut_off("Duz.", 0.8))  # "dur", misheard (live call 2026-12-20)
        self.assertTrue(talkflow.is_cut_off("Tamam anladım", 1.5))
        self.assertFalse(talkflow.is_cut_off("Ankara", 1.6))  # a longer word is a real answer
        self.assertFalse(talkflow.is_cut_off("Ankara'nın nüfusu kaç?", 1.0))


class AnnounceTests(unittest.TestCase):
    """A job finishing during a call is told at the next pause."""
    make = ConversationTests.make

    def test_announce_after_greeting(self):
        conv, frames, line, asked, hung = self.make([])
        conv.announce("demo projesindeki iş bitti.")
        conv.start()
        deadline = time.monotonic() + 5
        while b"bitti" not in bytes(line.played) and time.monotonic() < deadline:
            time.sleep(0.02)
        conv.stop()
        conv.join(2)
        played = bytes(line.played).decode("utf-8")
        self.assertTrue(played.startswith("Merhaba, dinliyorum.|"), played)
        self.assertIn("demo projesindeki iş bitti.|", played)
        self.assertEqual(asked, [])

    def test_job_greeting(self):
        conv, frames, line, asked, hung = self.make([], greeting="İş bitti. " + call.NOTIFY_TAIL)
        conv.start()
        deadline = time.monotonic() + 5
        while b"var mi" not in bytes(line.played).replace("ı".encode(), b"i") and time.monotonic() < deadline:
            time.sleep(0.02)
        conv.stop()
        conv.join(2)
        self.assertIn("Başka bir şey var mı?", bytes(line.played).decode("utf-8"))


class HoldTests(unittest.TestCase):
    """A sentence that trails off waits for the rest before the brain is asked."""
    make = ConversationTests.make
    speak_into = ConversationTests.speak_into

    def wait_asked(self, asked, n):
        deadline = time.monotonic() + 8
        while len(asked) < n and time.monotonic() < deadline:
            time.sleep(0.02)

    def test_joins_the_rest(self):
        reply = {"reply": "Tamam.", "conversation_id": "c1", "kind": "chat", "end": False}
        conv, frames, line, asked, hung = self.make([reply], heard=("Proje durumu ve", "testler geçti mi?"),
                                                    hold_s=3.0)
        conv.start()
        self.speak_into(conv, frames)
        deadline = time.monotonic() + 5
        while conv.held is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.speak_into(conv, frames)
        self.wait_asked(asked, 1)
        conv.stop()
        conv.join(2)
        self.assertEqual(asked, [("Proje durumu ve testler geçti mi?", None)])

    def test_answers_after_waiting(self):
        reply = {"reply": "Tamam.", "conversation_id": "c1", "kind": "chat", "end": False}
        conv, frames, line, asked, hung = self.make([reply], heard=("Bana şey...",), hold_s=0.3)
        conv.start()
        self.speak_into(conv, frames)
        self.wait_asked(asked, 1)
        conv.stop()
        conv.join(2)
        self.assertEqual(asked, [("Bana şey...", None)])


if __name__ == "__main__":
    unittest.main()


class NoticesTests(unittest.TestCase):
    def test_answered_call_carries_report(self):
        n = call.Notices()
        self.assertTrue(n.add(busy=False))
        n.keep("İş bitti.", dialing=True)
        self.assertEqual(n.connected(), "İş bitti. " + call.NOTIFY_TAIL)
        self.assertIsNone(n.connected())

    def test_unanswered_call_waits_for_callback(self):
        n = call.Notices()
        self.assertTrue(n.add(busy=False))
        n.keep("Birinci iş bitti.", dialing=True)
        n.unanswered()
        # a second report: no new call, it waits too
        self.assertFalse(n.add(busy=False))
        n.keep("İkinci iş bitti.", dialing=False)
        self.assertEqual(n.connected(), f"{call.MISSED_INTRO} Birinci iş bitti. İkinci iş bitti. {call.NOTIFY_TAIL}")
        self.assertIsNone(n.connected())
        self.assertTrue(n.add(busy=False))  # after the callback, the next report may call again

    def test_report_while_our_call_rings(self):
        n = call.Notices()
        n.add(busy=False)
        n.keep("A.", dialing=True)
        self.assertFalse(n.add(busy=True))
        n.keep("B.", dialing=bool(n.dialed))
        self.assertEqual(n.connected(), "A. B. " + call.NOTIFY_TAIL)

    def test_report_while_user_call_rings(self):
        n = call.Notices()
        self.assertFalse(n.add(busy=True))
        n.keep("A.", dialing=False)
        self.assertEqual(n.connected(), "A. " + call.NOTIFY_TAIL)  # we never called: no "Seni aramıştım"


class NetWatchTests(unittest.TestCase):
    def make(self, ips):
        self.t = [0.0]
        self.w = [1000.0]
        it = iter(ips)
        return call.NetWatch(probe=lambda: next(it), every=3.0, clock=lambda: self.t[0], wall=lambda: self.w[0])

    def step(self, nw, secs, slept=0.0):
        self.t[0] += secs
        self.w[0] += secs + slept
        return nw.check()

    def test_same_network_is_quiet(self):
        nw = self.make(["10.0.0.2", "10.0.0.2", "10.0.0.2"])
        self.assertIsNone(self.step(nw, 1))  # too soon: not even probed
        self.assertIsNone(self.step(nw, 3))
        self.assertIsNone(self.step(nw, 3))

    def test_new_network(self):
        nw = self.make(["10.0.0.2", "172.20.10.3"])
        self.assertIn("network changed", self.step(nw, 3))

    def test_lost_then_back(self):
        nw = self.make(["10.0.0.2", None, "172.20.10.3"])
        self.assertIsNone(self.step(nw, 3))
        self.assertIn("network changed", self.step(nw, 3))

    def test_wake_from_sleep(self):
        nw = self.make(["10.0.0.2", "10.0.0.2", "10.0.0.2"])
        self.assertEqual(self.step(nw, 3, slept=600), "woke from sleep")
        self.assertIsNone(self.step(nw, 3))

    def test_route_ip_returns_text_or_none(self):
        ip = call.route_ip()
        self.assertTrue(ip is None or ip.count(".") == 3)


class RegWatchTests(unittest.TestCase):
    def setUp(self):
        self.t = 0.0
        self.reg = call.RegWatch(again=5, failed=20, silent=660, clock=lambda: self.t)

    def after(self, secs, online=True):
        self.t += secs
        return self.reg.check(online)

    def test_renewed_registration_is_quiet(self):
        for _ in range(10):
            self.assertIsNone(self.after(295))
            self.reg.result(True)

    def test_one_failure_is_enough(self):
        self.reg.result(False)
        self.assertIsNone(self.after(4))
        self.assertEqual(self.after(1), "rebuild")
        self.assertIsNone(self.after(1))  # only once
        self.assertEqual(self.after(14), "restart")

    def test_failing_again_does_not_push_the_restart_back(self):
        self.reg.result(False)
        self.assertEqual(self.after(15), "rebuild")
        self.reg.result(False)
        self.assertEqual(self.after(5), "restart")

    def test_recovery_ends_the_failure(self):
        self.reg.result(False)
        self.assertEqual(self.after(5), "rebuild")
        self.reg.result(True)
        self.assertIsNone(self.after(30))
        self.reg.result(False)
        self.assertEqual(self.after(5), "rebuild")  # a later failure gets its own new try

    def test_no_answer_at_all(self):
        self.assertIsNone(self.after(659))
        self.assertEqual(self.after(1), "restart")

    def test_waits_for_the_network(self):
        self.reg.result(False)
        self.assertIsNone(self.after(5000, online=False))
        self.assertIsNone(self.after(4))
        self.assertEqual(self.after(1), "rebuild")


class ControlSocketTests(unittest.TestCase):
    TARGET = "sip:me@example.org"

    class Phone:
        def __init__(self):
            self.call = None
            self.commands = queue.Queue()
            self.did = []

        def dial(self, uri):
            self.did.append(("dial", uri))

        def notify(self, text, uri):
            self.did.append(("notify", text, uri))

        def rebuild(self, reason):
            self.did.append(("rebuild",))

        def drain(self):
            while not self.commands.empty():
                self.commands.get()()
            return self.did

    def test_commands(self):
        phone = self.Phone()
        self.assertEqual(call.run_command(phone, "dial", self.TARGET), "ok")
        self.assertEqual(call.run_command(phone, "notify iş  bitti", self.TARGET), "ok")
        self.assertEqual(call.run_command(phone, "reconnect", self.TARGET), "ok")
        self.assertEqual(phone.did, [])  # nothing runs on the socket's own thread
        self.assertEqual(phone.drain(), [("dial", self.TARGET), ("notify", "iş  bitti", self.TARGET), ("rebuild",)])
        for bad in ("", "notify", "nonsense"):
            self.assertEqual(call.run_command(phone, bad, self.TARGET), "unknown command")

    def test_dial_during_a_call_is_busy(self):
        phone = self.Phone()
        phone.call = object()
        self.assertEqual(call.run_command(phone, "dial", self.TARGET), "busy")
        self.assertTrue(phone.commands.empty())

    def test_client_that_goes_away_does_not_stop_the_listener(self):
        old = os.environ.get("CALL_TARGET")
        os.environ["CALL_TARGET"] = self.TARGET
        self.addCleanup(lambda: os.environ.pop("CALL_TARGET") if old is None
                        else os.environ.__setitem__("CALL_TARGET", old))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "s")
        phone = self.Phone()
        call.listen_commands(phone, path)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        for _ in range(5):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.connect(path)
        self.assertEqual(callctl.send("dial", path), "ok")
        self.assertEqual(phone.drain(), [("dial", self.TARGET)])

        # Clients waiting behind a slow one: the next command waits its turn, it is not refused.
        slow = [socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) for _ in range(4)]
        for s in slow:
            self.addCleanup(s.close)
            s.settimeout(2)
            s.connect(path)
            time.sleep(0.05)  # the first one is accepted and keeps the listener busy
        threading.Timer(0.3, lambda: [s.close() for s in slow]).start()
        self.assertEqual(callctl.send("dial", path), "ok")

