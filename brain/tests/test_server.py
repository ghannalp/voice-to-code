import http.client
import json
import os
import socket
import threading
import time

import helpers
import db
import server
import worker

ROUTER_CHAT = {"router": {"structured_output": {"kind": "chat", "reply": "Bu bir meşe ağacı.",
                                                 "project": None, "task": None}}}


class ServerTests(helpers.BrainCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(("127.0.0.1", 0))
        self.port = self.srv.server_address[1]
        self.token = self.srv.token
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))

    def req(self, method, path, body=None, token="good"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {}
        if token == "good":
            h["Authorization"] = "Bearer " + self.token
        elif token:
            h["Authorization"] = "Bearer " + token
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = json.loads(r.read().decode())
        c.close()
        return r.status, data

    def test_listens_on_an_address_that_is_not_there_yet(self):
        srv = server.make_server(("192.0.2.1", 0))  # TEST-NET-1: like Tailscale's address right after boot
        srv.server_close()

    def call_service(self, answer):
        """A stand-in for the voice-call control socket; returns the lines it was sent."""
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(os.environ["CALL_SOCKET"])
        srv.listen(1)
        srv.settimeout(5)
        self.addCleanup(srv.close)
        got = []

        def serve():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                got.append(conn.recv(4096).decode("utf-8"))
                conn.sendall(answer)

        threading.Thread(target=serve, daemon=True).start()
        return got

    def test_call_me(self):
        got = self.call_service(b"ok\n")
        # the phone sends its token in the body; a number in the request is ignored
        st, out = self.req("POST", "/call", {"token": self.token, "uri": "sip:someone@else.example"}, token=None)
        self.assertEqual((st, out["ok"]), (200, True))
        self.assertEqual(got, ["dial\n"])

    def test_call_me_while_in_a_call(self):
        self.call_service(b"busy\n")
        self.assertEqual(self.req("POST", "/call", {})[0], 409)

    def test_call_me_without_the_call_service(self):
        self.assertEqual(self.req("POST", "/call", {})[0], 503)

    def test_call_me_needs_the_token(self):
        got = self.call_service(b"ok\n")
        self.assertEqual(self.req("POST", "/call", {}, token=None)[0], 401)
        self.assertEqual(self.req("POST", "/call", {"token": "wrong"}, token=None)[0], 401)
        self.assertEqual(self.req("GET", "/call")[0], 404)
        self.assertEqual(got, [])

    def test_health_open(self):
        self.assertEqual(self.req("GET", "/health", token=None), (200, {"ok": True}))

    def test_auth(self):
        self.assertEqual(self.req("POST", "/talk", {"text": "x"}, token=None)[0], 401)
        self.assertEqual(self.req("POST", "/talk", {"text": "x"}, token="wrong")[0], 401)
        self.assertEqual(self.req("GET", "/jobs", token="wrong")[0], 401)
        self.assertEqual(self.req("GET", "/jobs")[0], 200)

    def test_token_file_created_0600(self):
        import os
        self.assertEqual(os.stat(os.environ["BRAIN_TOKEN_FILE"]).st_mode & 0o777, 0o600)

    def test_chat(self):
        self.set_reply(ROUTER_CHAT)
        st, out = self.req("POST", "/talk", {"text": "şu ağaç hangi tür?"})
        self.assertEqual(st, 200)
        self.assertEqual(out["reply"], "Bu bir meşe ağacı.")
        self.assertEqual(out["kind"], "chat")
        self.assertTrue(out["conversation_id"])
        self.assertNotIn("job_id", out)
        argv = self.calls()[0]["argv"]
        self.assertIn("--json-schema", argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "WebSearch,WebFetch")
        self.assertNotIn("--resume", argv)

    def test_bad_requests(self):
        self.assertEqual(self.req("POST", "/talk", {})[0], 400)
        self.assertEqual(self.req("POST", "/talk", {"text": "x" * 70000})[0], 413)
        self.assertEqual(self.req("GET", "/nope")[0], 404)
        self.assertEqual(self.req("GET", "/jobs/99")[0], 404)

    def test_project_question(self):
        self.make_repo("voice-to-code")
        self.set_reply({
            "router": {"structured_output": {"kind": "project_question", "reply": "Bakıyorum.",
                                             "project": "voice-to-code", "task": None}},
            "question": {"result": "Faz bir bitti, faz iki sürüyor."}})
        st, out = self.req("POST", "/talk", {"text": "voice to code ne durumda?"})
        self.assertEqual(out["reply"], "Faz bir bitti, faz iki sürüyor.")
        self.assertEqual(out["kind"], "project_question")
        q = self.calls()[1]
        self.assertTrue(q["cwd"].endswith("voice-to-code"))
        argv = q["argv"]
        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob,Bash")
        allowed = argv[argv.index("--allowedTools") + 1:]
        self.assertEqual(allowed, ["Bash(git log:*)", "Bash(git status:*)", "Bash(git diff:*)"])
        self.assertNotIn("Edit", " ".join(argv[argv.index("--tools"):]))

    def test_project_task_creates_job(self):
        self.make_repo("voice-to-code")
        self.set_reply({"router": {"structured_output": {
            "kind": "project_task", "reply": "Tamam, başlıyorum.", "project": "voice-to-code",
            "task": "Add an install section to the README."}}})
        st, out = self.req("POST", "/talk", {"text": "README'ye kurulum ekle"})
        self.assertEqual(out["reply"], "Tamam, başlıyorum.")
        self.assertEqual(out["kind"], "project_task")
        st, job = self.req("GET", f"/jobs/{out['job_id']}")
        self.assertEqual((job["status"], job["project"]), ("queued", "voice-to-code"))
        self.assertEqual(len(self.req("GET", "/jobs")[1]["jobs"]), 1)

    def test_unknown_project_makes_no_job(self):
        self.set_reply({"router": {"structured_output": {
            "kind": "project_task", "reply": "ok", "project": "../etc", "task": "x"}}})
        st, out = self.req("POST", "/talk", {"text": "bir şey yap"})
        self.assertNotIn("job_id", out)
        self.assertEqual(self.req("GET", "/jobs")[1]["jobs"], [])

    def test_conversation_resume_and_expiry(self):
        self.set_reply({"router": {**ROUTER_CHAT["router"], "session_id": "sess-A"}})
        _, first = self.req("POST", "/talk", {"text": "bir"})
        cid = first["conversation_id"]
        _, second = self.req("POST", "/talk", {"text": "iki", "conversation_id": cid})
        self.assertEqual(second["conversation_id"], cid)
        argv = self.calls()[1]["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], "sess-A")
        # expire it: last turn 11 minutes ago
        conn = db.connect()
        conn.execute("UPDATE conversations SET updated_at=?", (time.time() - 660,))
        conn.commit()
        conn.close()
        _, third = self.req("POST", "/talk", {"text": "üç", "conversation_id": cid})
        self.assertNotEqual(third["conversation_id"], cid)
        self.assertNotIn("--resume", self.calls()[2]["argv"])
        # unknown id -> new id
        _, fourth = self.req("POST", "/talk", {"text": "dört", "conversation_id": "bogus"})
        self.assertNotEqual(fourth["conversation_id"], "bogus")

    def test_bad_json_from_claude(self):
        self.set_reply({"router": {"raw": "this is not json"}})
        st, out = self.req("POST", "/talk", {"text": "merhaba"})
        self.assertEqual(st, 200)
        self.assertEqual(out["reply"], "Bir sorun oldu, tekrar dener misin?")

    def test_missing_fields_and_is_error(self):
        self.set_reply({"router": {"structured_output": {"kind": "chat"}}})
        self.assertEqual(self.req("POST", "/talk", {"text": "a"})[1]["reply"],
                         "Bir sorun oldu, tekrar dener misin?")
        self.set_reply({"router": {"is_error": True, "result": "boom"}})
        self.assertEqual(self.req("POST", "/talk", {"text": "a"})[1]["reply"],
                         "Bir sorun oldu, tekrar dener misin?")

    def test_router_timeout(self):
        import os
        os.environ["BRAIN_ROUTER_TIMEOUT"] = "0.5"
        self.set_reply({"router": {**ROUTER_CHAT["router"], "sleep": 5}})
        t = time.time()
        st, out = self.req("POST", "/talk", {"text": "merhaba"})
        self.assertLess(time.time() - t, 4)
        self.assertIn("Üzgünüm", out["reply"])

    def ask_system(self):
        self.set_reply({"router": {"structured_output": {
            "kind": "system_task", "reply": "İndirilenler klasörünü temizleyeceğim.", "project": None,
            "task": "Empty ~/Downloads."}}})
        _, out = self.req("POST", "/talk", {"text": "Deck'te indirilenleri temizle"})
        self.assertEqual(out["reply"], "İndirilenler klasörünü temizleyeceğim. Onaylıyor musun?")
        self.assertNotIn("job_id", out)
        self.assertEqual(self.req("GET", "/jobs")[1]["jobs"], [])
        return out["conversation_id"]

    def test_system_task_needs_yes(self):
        cid = self.ask_system()
        n = len(self.calls())
        _, out = self.req("POST", "/talk", {"text": "Evet, onaylıyorum.", "conversation_id": cid})
        # no worker here, so the short wait runs out: it goes on in the background
        self.assertEqual((out["kind"], out["end"]), ("system_start", False))
        self.assertEqual(out["reply"], "Biraz uzun sürecek, arka planda devam ediyorum.")
        self.assertEqual(len(self.calls()), n)  # no Claude call for the "evet"
        st, job = self.req("GET", f"/jobs/{out['job_id']}")
        self.assertEqual((job["status"], job["project"], job["task"]), ("queued", "(sistem)", "Empty ~/Downloads."))
        # a second "evet" does not start it again
        _, again = self.req("POST", "/talk", {"text": "evet", "conversation_id": cid})
        self.assertEqual(again["kind"], "go_on")
        self.assertEqual(len(self.req("GET", "/jobs")[1]["jobs"]), 1)

    def test_quick_system_task_answers_with_result_and_ends(self):
        os.makedirs(os.environ["BRAIN_SYSTEM_DIR"])
        os.environ["BRAIN_SYSTEM_WAIT"] = "10"
        os.environ["BRAIN_FOLLOWUP"] = "Başka bir şey var mı?"
        cid = self.ask_system()
        self.set_reply({"job": {"structured_output": {"summary_tr": "Parlaklığı yarıya indirdim."}}})

        def run_worker():
            conn = db.connect()
            for _ in range(100):
                if worker.process_one(conn):
                    break
                time.sleep(0.05)
            conn.close()
        t = threading.Thread(target=run_worker)
        t.start()
        _, out = self.req("POST", "/talk", {"text": "evet", "conversation_id": cid})
        t.join()
        self.assertEqual((out["reply"], out["kind"], out["end"]), ("Parlaklığı yarıya indirdim.", "end", True))
        self.assertEqual(out["action"], "system_done")

    def ask_laptop(self):
        self.set_reply({"router": {"structured_output": {
            "kind": "laptop_task", "reply": "Bilgisayarın ekranını karartacağım.", "project": None,
            "task": "Dim the screen."}}})
        _, out = self.req("POST", "/talk", {"text": "bilgisayarın ekranını kısar mısın"})
        return out

    def test_laptop_task_not_set_up(self):
        out = self.ask_laptop()
        self.assertIn("ayarı yapılmamış", out["reply"])
        _, again = self.req("POST", "/talk", {"text": "evet", "conversation_id": out["conversation_id"]})
        self.assertEqual(self.req("GET", "/jobs")[1]["jobs"], [])

    def test_laptop_task_needs_yes(self):
        self.fake_laptop("{}")
        out = self.ask_laptop()
        self.assertEqual(out["reply"], "Bilgisayarın ekranını karartacağım. Onaylıyor musun?")
        _, out = self.req("POST", "/talk", {"text": "evet", "conversation_id": out["conversation_id"]})
        st, job = self.req("GET", f"/jobs/{out['job_id']}")
        self.assertEqual((job["project"], job["task"]), ("(laptop)", "Dim the screen."))

    def test_silence_ends(self):
        st, out = self.req("POST", "/talk", {"text": "  "})
        self.assertEqual((st, out["kind"], out["end"]), (200, "end", True))
        self.assertEqual(self.calls(), [])

    def test_system_task_no_and_other(self):
        cid = self.ask_system()
        _, out = self.req("POST", "/talk", {"text": "hayır", "conversation_id": cid})
        self.assertEqual((out["kind"], out["end"]), ("system_cancel", False))
        self.assertEqual(self.req("GET", "/jobs")[1]["jobs"], [])
        cid = self.ask_system()
        self.set_reply(ROUTER_CHAT)
        _, out = self.req("POST", "/talk", {"text": "şu ağaç hangi tür?", "conversation_id": cid})
        self.assertEqual(out["kind"], "chat")
        _, out = self.req("POST", "/talk", {"text": "evet", "conversation_id": cid})
        self.assertEqual(out["kind"], "go_on")  # the dropped task is not started later
        self.assertEqual(self.req("GET", "/jobs")[1]["jobs"], [])

    def test_system_task_expires(self):
        cid = self.ask_system()
        conn = db.connect()
        conn.execute("UPDATE pending SET created_at=?", (time.time() - 300,))
        conn.commit()
        conn.close()
        _, out = self.req("POST", "/talk", {"text": "evet", "conversation_id": cid})
        self.assertEqual(out["kind"], "go_on")
        self.assertEqual(self.req("GET", "/jobs")[1]["jobs"], [])

    def test_approve(self):
        conn = db.connect()
        jid = db.add_job(conn, "demo", "t")
        self.assertEqual(self.req("POST", f"/jobs/{jid}/approve")[0], 409)  # queued
        db.update_job(conn, jid, status="ready")
        st, job = self.req("POST", f"/jobs/{jid}/approve")
        self.assertEqual((st, job["status"]), (200, "approved"))
        self.assertEqual(self.req("POST", "/jobs/999/approve")[0], 404)
        conn.close()

    def test_end_needs_no_claude(self):
        st, out = self.req("POST", "/talk", {"text": "Hayır teşekkürler"})
        self.assertEqual((st, out["end"], out["kind"]), (200, True, "end"))
        self.assertEqual(self.calls(), [])

    def test_followup_added(self):
        os.environ["BRAIN_FOLLOWUP"] = "Başka bir şey var mı?"
        self.set_reply(ROUTER_CHAT)
        _, out = self.req("POST", "/talk", {"text": "şu ağaç hangi tür?"})
        self.assertEqual(out["reply"], "Bu bir meşe ağacı. Başka bir şey var mı?")
        self.assertFalse(out["end"])

    def test_router_model_setting(self):
        os.environ["BRAIN_ROUTER_MODEL"] = "haiku"
        self.set_reply(ROUTER_CHAT)
        self.req("POST", "/talk", {"text": "merhaba"})
        argv = self.calls()[0]["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
