import json
import os
import sys

import helpers
import db
import worker

JOB_OK = {"job": {"structured_output": {"summary_tr": "README güncellendi.",
                                        "commit_message": "Add install section"},
                  "write": {"INSTALL.md": "steps\n"}}}


class WorkerTests(helpers.BrainCase):
    def queue(self, project="demo", task="Add install docs"):
        conn = db.connect()
        jid = db.add_job(conn, project, task)
        return conn, jid

    def test_happy_path_and_push(self):
        repo, remote = self.make_repo("demo")
        head_before = helpers.sh(repo, "git", "rev-parse", "HEAD")
        self.set_reply(JOB_OK)
        conn, jid = self.queue()
        self.assertTrue(worker.process_one(conn))
        job = db.get_job(conn, jid)
        self.assertEqual(job["status"], "ready", job["error"])
        self.assertEqual(job["summary"], "README güncellendi.")
        self.assertTrue(job["branch"].startswith(f"voice/{jid}-add-install-docs"))
        clone = os.path.join(os.environ["BRAIN_WORK"], f"demo-{jid}")
        self.assertEqual(helpers.sh(clone, "git", "log", "-1", "--format=%s").strip(), "Add install section")
        self.assertEqual(helpers.sh(clone, "git", "branch", "--show-current").strip(), job["branch"])
        # original repo untouched
        self.assertEqual(helpers.sh(repo, "git", "rev-parse", "HEAD"), head_before)
        self.assertEqual(helpers.sh(repo, "git", "status", "--porcelain"), "")
        self.assertEqual(helpers.sh(repo, "git", "branch", "--show-current").strip(), "main")
        self.assertFalse(os.path.exists(os.path.join(repo, "INSTALL.md")))
        # clone points to the project's own origin; claude ran in the clone with expected flags
        self.assertEqual(helpers.sh(clone, "git", "remote", "get-url", "origin").strip(), remote)
        call = self.calls()[0]
        self.assertEqual(call["cwd"], clone)
        self.assertIn("acceptEdits", call["argv"])
        self.assertTrue(os.path.exists(job["log_path"]))
        # not pushed before approval
        self.assertNotIn(job["branch"], helpers.sh(remote, "git", "branch", "--list"))
        self.assertFalse(worker.process_one(conn))  # nothing else to do
        self.assertEqual(db.get_job(conn, jid)["status"], "ready")
        # approve -> push
        self.assertTrue(db.approve_job(conn, jid))
        self.assertTrue(worker.process_one(conn))
        job = db.get_job(conn, jid)
        self.assertEqual(job["status"], "pushed", job["error"])
        self.assertIn(job["branch"], helpers.sh(remote, "git", "branch", "--list"))

    def test_system_job(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        os.environ["BRAIN_SYSTEM_DIR"] = home
        self.set_reply({"job": {"structured_output": {"summary_tr": "Klasörü temizledim."}}})
        conn, jid = self.queue(project="(sistem)", task="Empty ~/Downloads.")
        self.assertTrue(worker.process_one(conn))
        job = db.get_job(conn, jid)
        self.assertEqual((job["status"], job["summary"]), ("done", "Klasörü temizledim."), job["error"])
        call = self.calls()[0]
        self.assertEqual(call["cwd"], home)
        self.assertIn("bypassPermissions", call["argv"])
        self.assertNotIn("--allowedTools", call["argv"])
        self.assertTrue(call["argv"][1].startswith("Empty ~/Downloads."))
        work = os.environ["BRAIN_WORK"]
        self.assertFalse(os.path.isdir(work) and os.listdir(work))  # no clone, no git
        self.assertFalse(worker.process_one(conn))  # "done" is final: nothing to push

    def test_laptop_job(self):
        stdin = self.fake_laptop(json.dumps({"type": "result", "is_error": False,
                                             "structured_output": {"summary_tr": "Ekranı kararttım."}}))
        conn, jid = self.queue(project="(laptop)", task="Dim the screen.")
        self.assertTrue(worker.process_one(conn))
        job = db.get_job(conn, jid)
        self.assertEqual((job["status"], job["summary"]), ("done", "Ekranı kararttım."), job["error"])
        self.assertEqual(open(stdin).read(), "Dim the screen.")
        self.assertEqual(self.calls(), [])  # the Deck's own Claude is not used

    def test_laptop_off(self):
        self.fake_laptop("", code=255)
        conn, jid = self.queue(project="(laptop)", task="Dim the screen.")
        worker.process_one(conn)
        job = db.get_job(conn, jid)
        self.assertEqual(job["status"], "done")
        self.assertIn("ulaşamadım", job["summary"])

    def test_laptop_error_fails(self):
        self.fake_laptop(json.dumps({"is_error": True, "result": "x"}), code=1)
        conn, jid = self.queue(project="(laptop)", task="Dim the screen.")
        worker.process_one(conn)
        self.assertEqual(db.get_job(conn, jid)["status"], "failed")

    def test_no_changes_fails(self):
        self.make_repo("demo")
        self.set_reply({"job": {"structured_output": {"summary_tr": "x", "commit_message": "y"}}})
        conn, jid = self.queue()
        worker.process_one(conn)
        job = db.get_job(conn, jid)
        self.assertEqual(job["status"], "failed")
        self.assertIn("no changes", job["error"])

    def test_timeout_fails_job(self):
        self.make_repo("demo")
        os.environ["BRAIN_JOB_TIMEOUT"] = "0.5"
        self.set_reply({"job": {**JOB_OK["job"], "sleep": 5}})
        conn, jid = self.queue()
        worker.process_one(conn)
        job = db.get_job(conn, jid)
        self.assertEqual(job["status"], "failed")
        self.assertIn("timeout", job["error"])

    def test_bad_json_fails_job(self):
        self.make_repo("demo")
        self.set_reply({"job": {"raw": "garbage"}})
        conn, jid = self.queue()
        worker.process_one(conn)
        self.assertEqual(db.get_job(conn, jid)["status"], "failed")

    def test_unknown_project_fails(self):
        conn, jid = self.queue(project="ghost")
        worker.process_one(conn)
        self.assertEqual(db.get_job(conn, jid)["status"], "failed")

    def test_requeue_running(self):
        conn, jid = self.queue()
        db.update_job(conn, jid, status="running")
        db.requeue_running(conn)
        self.assertEqual(db.get_job(conn, jid)["status"], "queued")

    def test_approve_without_origin_fails_push(self):
        self.make_repo("demo", with_remote=False)
        self.set_reply(JOB_OK)
        conn, jid = self.queue()
        worker.process_one(conn)
        self.assertEqual(db.get_job(conn, jid)["status"], "ready")
        db.approve_job(conn, jid)
        worker.process_one(conn)
        self.assertEqual(db.get_job(conn, jid)["status"], "failed")

    def test_sigterm_script_exits(self):
        import signal, subprocess, sys, time
        env = dict(os.environ, BRAIN_POLL="0.2")
        p = subprocess.Popen([sys.executable, os.path.join(helpers.HERE, "..", "worker.py")], env=env,
                             stderr=subprocess.PIPE, text=True)
        time.sleep(1)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=10), 0)
        p.stderr.close()


class AutoApproveTests(helpers.BrainCase):
    def run_job(self, reply):
        repo, remote = self.make_repo("demo")
        os.environ["BRAIN_AUTO_APPROVE"] = "1"
        self.set_reply(reply)
        conn = db.connect()
        jid = db.add_job(conn, "demo", "Add install docs")
        worker.process_one(conn)
        return conn, jid, remote

    def test_auto_pushes(self):
        conn, jid, remote = self.run_job(JOB_OK)
        self.assertEqual(db.get_job(conn, jid)["status"], "approved")
        worker.process_one(conn)
        job = db.get_job(conn, jid)
        self.assertEqual(job["status"], "pushed", job["error"])
        self.assertIn(job["branch"], helpers.sh(remote, "git", "branch", "--list"))

    def test_secret_holds(self):
        reply = {"job": {"structured_output": {"summary_tr": "Eklendi.", "commit_message": "Add host"},
                         "write": {"hosts.txt": "server 10.1.2.3\n"}}}
        conn, jid, _ = self.run_job(reply)
        job = db.get_job(conn, jid)
        self.assertEqual(job["status"], "ready")
        self.assertIn("IP adresi", job["summary"])

    def test_secret_patterns(self):
        self.assertEqual(worker.secret_hits("+a = 1\n+b = '127.0.0.1'\n+mail brain@localhost"), [])
        self.assertEqual(worker.secret_hits("+key = 'sk-ant-abc'"), ["anahtar"])
        self.assertEqual(worker.secret_hits("+x@mail.test"), ["e-posta"])
        self.assertEqual(worker.secret_hits("-removed 10.0.0.1"), [])


class NotifyTests(helpers.BrainCase):
    """A finished job makes the Deck call (through the voice-call control socket)."""

    def listen(self):
        import socket
        import threading
        path = os.environ["CALL_SOCKET"]
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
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
                conn.sendall(b"ok\n")

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        return got, t

    def job(self, **kw):
        j = {"id": 7, "project": "demo", "status": "pushed", "summary": "README güncellendi.",
             "created_at": 1000.0, "updated_at": 1300.0}
        j.update(kw)
        return j

    def test_messages(self):
        self.assertEqual(worker.job_message(self.job()),
                         "demo projesindeki iş bitti ve GitHub'a gönderildi. README güncellendi.")
        self.assertIn("hazır", worker.job_message(self.job(status="ready")))
        self.assertIn("başarısız", worker.job_message(self.job(status="failed")))
        self.assertIsNone(worker.job_message(self.job(status="approved")))
        sys_job = self.job(project=worker.config.SYSTEM_PROJECT, status="done", summary="Kuruldu.")
        self.assertEqual(worker.job_message(sys_job), "Steam Deck'teki iş bitti. Kuruldu.")
        # a quick one was already answered in the talk itself
        self.assertIsNone(worker.job_message(dict(sys_job, updated_at=1001.0)))
        lap = self.job(project=worker.config.LAPTOP_PROJECT, status="failed")
        self.assertIn("Bilgisayardaki", worker.job_message(lap))

    def test_calls_over_socket(self):
        got, t = self.listen()
        self.assertEqual(worker.notify(self.job(summary="Bir\nsatır  daha.")), "ok")
        t.join(5)
        self.assertEqual(got, ["notify demo projesindeki iş bitti ve GitHub'a gönderildi. Bir satır daha.\n"])

    def test_quiet_hours_and_off(self):
        got, t = self.listen()
        os.environ["BRAIN_CALL_QUIET"] = "0-24"
        self.assertIsNone(worker.notify(self.job()))
        os.environ["BRAIN_CALL_QUIET"] = ""
        os.environ["BRAIN_CALL_ON_JOB"] = "0"
        self.assertIsNone(worker.notify(self.job()))
        self.assertEqual(got, [])

    def test_quiet_window_wraps_midnight(self):
        self.assertTrue(worker._quiet(23, (23, 8)))
        self.assertTrue(worker._quiet(3, (23, 8)))
        self.assertFalse(worker._quiet(8, (23, 8)))
        self.assertFalse(worker._quiet(14, (23, 8)))
        self.assertTrue(worker._quiet(14, (13, 15)))
        self.assertFalse(worker._quiet(14, None))

    def test_service_down_is_not_an_error(self):
        self.assertIsNone(worker.notify(self.job()))  # no socket: logged, job flow goes on
