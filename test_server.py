import http.client
import json
import shutil
import tempfile
import threading
import unittest

import server

TOKEN = "t" * 48


def make_cfg(**overrides):
    cfg = server.load_config({
        "ANTHROPIC_API_KEY": "sk-test",
        "ULTRON_APP_TOKEN": TOKEN,
        "HOST": "127.0.0.1",
        "PORT": "0",
        "ULTRON_RATE_PER_MIN": "1000",
    })
    cfg["backup_dir"] = tempfile.mkdtemp()
    cfg.update(overrides)
    return cfg


class FakeModel:
    def __init__(self, reply="হ্যালো! / Hello!", error=None):
        self.reply = reply
        self.error = error
        self.calls = []

    def __call__(self, cfg, messages):
        self.calls.append(messages)
        if self.error:
            raise self.error
        return self.reply


class ServerTestCase(unittest.TestCase):
    def start(self, model=None, cfg=None):
        self.model = model or FakeModel()
        self.srv = server.build_server(cfg or make_cfg(), self.model)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        if hasattr(self, "srv"):
            self.srv.shutdown()
            self.srv.server_close()

    def request(self, method, path, body=None, token=TOKEN, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-ULTRON-Token"] = token
        data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, payload


class ConfigTests(unittest.TestCase):
    def test_missing_api_key_rejected(self):
        with self.assertRaises(ValueError):
            server.load_config({"ULTRON_APP_TOKEN": TOKEN})

    def test_short_token_rejected(self):
        with self.assertRaises(ValueError):
            server.load_config({"ANTHROPIC_API_KEY": "x", "ULTRON_APP_TOKEN": "short"})

    def test_defaults(self):
        cfg = make_cfg()
        self.assertEqual(cfg["model"], server.DEFAULT_MODEL)
        self.assertEqual(cfg["host"], "127.0.0.1")


class ValidationTests(unittest.TestCase):
    def test_message_required(self):
        with self.assertRaises(server.BadRequest):
            server.validate_request({"message": "   "})
        with self.assertRaises(server.BadRequest):
            server.validate_request({})

    def test_message_too_long(self):
        with self.assertRaises(server.BadRequest):
            server.validate_request({"message": "a" * (server.MAX_MESSAGE_CHARS + 1)})

    def test_history_must_be_list_with_valid_roles(self):
        with self.assertRaises(server.BadRequest):
            server.validate_request({"message": "hi", "history": "nope"})
        with self.assertRaises(server.BadRequest):
            server.validate_request({"message": "hi", "history": [{"role": "system", "content": "x"}]})

    def test_history_keeps_most_recent_items(self):
        history = [{"role": "user" if i % 2 == 0 else "assistant", "content": str(i)}
                   for i in range(50)]
        _, clean = server.validate_request({"message": "hi", "history": history})
        self.assertEqual(len(clean), server.MAX_HISTORY_ITEMS)
        self.assertEqual(clean[-1]["content"], "49")


class NormalizeTests(unittest.TestCase):
    def test_drops_leading_assistant_and_merges_same_role(self):
        history = [
            {"role": "assistant", "content": "a0"},
            {"role": "user", "content": "u1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "a1"},
        ]
        msgs = server.normalize_messages(history, "now")
        self.assertEqual(msgs, [
            {"role": "user", "content": "u1\nu2"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "now"},
        ])

    def test_merges_new_message_into_trailing_user_turn(self):
        msgs = server.normalize_messages([{"role": "user", "content": "u1"}], "u2")
        self.assertEqual(msgs, [{"role": "user", "content": "u1\nu2"}])

    def test_empty_history(self):
        self.assertEqual(server.normalize_messages([], "hi"), [{"role": "user", "content": "hi"}])


class RateLimiterTests(unittest.TestCase):
    def test_limit_and_window(self):
        now = [0.0]
        limiter = server.RateLimiter(2, clock=lambda: now[0])
        self.assertTrue(limiter.allow("k"))
        self.assertTrue(limiter.allow("k"))
        self.assertFalse(limiter.allow("k"))
        now[0] = 61.0
        self.assertTrue(limiter.allow("k"))


class HttpTests(ServerTestCase):
    def test_health(self):
        self.start()
        status, body = self.request("GET", "/health", token=None)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "ok"})

    def test_missing_token_is_unauthorized(self):
        self.start()
        status, _ = self.request("POST", "/chat", {"message": "hi"}, token=None)
        self.assertEqual(status, 401)
        self.assertEqual(self.model.calls, [])

    def test_wrong_token_is_unauthorized(self):
        self.start()
        status, _ = self.request("POST", "/chat", {"message": "hi"}, token="x" * 48)
        self.assertEqual(status, 401)

    def test_success_returns_reply(self):
        self.start(FakeModel(reply="নমস্কার"))
        status, body = self.request("POST", "/chat", {"message": "হ্যালো"})
        self.assertEqual(status, 200)
        self.assertEqual(body, {"reply": "নমস্কার"})
        self.assertEqual(self.model.calls[0], [{"role": "user", "content": "হ্যালো"}])

    def test_history_is_forwarded(self):
        self.start()
        self.request("POST", "/chat", {
            "message": "and now?",
            "history": [{"role": "user", "content": "first"},
                        {"role": "assistant", "content": "answer"}],
        })
        self.assertEqual(self.model.calls[0][-1], {"role": "user", "content": "and now?"})
        self.assertEqual(len(self.model.calls[0]), 3)

    def test_invalid_json_is_400(self):
        self.start()
        status, _ = self.request("POST", "/chat", raw=b"{not json")
        self.assertEqual(status, 400)

    def test_empty_message_is_400(self):
        self.start()
        status, body = self.request("POST", "/chat", {"message": ""})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_unknown_path_is_404(self):
        self.start()
        status, _ = self.request("POST", "/other", {"message": "hi"})
        self.assertEqual(status, 404)

    def test_upstream_failure_is_502_without_leaking_details(self):
        self.start(FakeModel(error=server.UpstreamError("secret internal detail")))
        status, body = self.request("POST", "/chat", {"message": "hi"})
        self.assertEqual(status, 502)
        self.assertNotIn("secret", json.dumps(body))

    def test_rate_limit_returns_429(self):
        self.start(cfg=make_cfg(rate_limit_per_min=2))
        self.assertEqual(self.request("POST", "/chat", {"message": "1"})[0], 200)
        self.assertEqual(self.request("POST", "/chat", {"message": "2"})[0], 200)
        self.assertEqual(self.request("POST", "/chat", {"message": "3"})[0], 429)


class CallAnthropicTests(unittest.TestCase):
    def test_text_blocks_are_joined(self):
        import io
        from unittest import mock

        fake = {"content": [{"type": "text", "text": "একটি "}, {"type": "tool_use"},
                            {"type": "text", "text": "উত্তর"}]}
        resp = mock.MagicMock()
        resp.read.return_value = json.dumps(fake).encode("utf-8")
        resp.__enter__.return_value = resp
        with mock.patch("server.urllib.request.urlopen", return_value=resp) as up:
            reply = server.call_anthropic(make_cfg(), [{"role": "user", "content": "hi"}])
        self.assertEqual(reply, "একটি উত্তর")
        sent = up.call_args[0][0]
        self.assertEqual(sent.get_header("X-api-key"), "sk-test")
        self.assertIn("claude", json.loads(sent.data)["model"])

    def test_empty_content_gives_fallback(self):
        from unittest import mock
        resp = mock.MagicMock()
        resp.read.return_value = b'{"content": []}'
        resp.__enter__.return_value = resp
        with mock.patch("server.urllib.request.urlopen", return_value=resp):
            reply = server.call_anthropic(make_cfg(), [{"role": "user", "content": "hi"}])
        self.assertEqual(reply, server.FALLBACK_REPLY)


class BackupTests(ServerTestCase):
    def tearDown(self):
        super().tearDown()
        if hasattr(self, "cfg"):
            shutil.rmtree(self.cfg["backup_dir"], ignore_errors=True)

    def start_backup(self):
        self.cfg = make_cfg()
        self.start(cfg=self.cfg)

    def test_no_backup_yet_is_404(self):
        self.start_backup()
        status, _ = self.request("GET", "/backup")
        self.assertEqual(status, 404)

    def test_backup_requires_token(self):
        self.start_backup()
        self.assertEqual(self.request("POST", "/backup", {"messages": [], "pending": []}, token=None)[0], 401)
        self.assertEqual(self.request("GET", "/backup", token="x" * 48)[0], 401)

    def test_backup_round_trip(self):
        self.start_backup()
        data = {"messages": [{"who": "You", "text": "আজ কত তারিখ"}], "pending": ["প্রশ্ন"]}
        status, body = self.request("POST", "/backup", data)
        self.assertEqual(status, 200)
        self.assertTrue(body["saved"])
        status, restored = self.request("GET", "/backup")
        self.assertEqual(status, 200)
        self.assertEqual(restored, data)

    def test_invalid_backup_is_rejected(self):
        self.start_backup()
        self.assertEqual(self.request("POST", "/backup", {"messages": "nope"})[0], 400)
        self.assertEqual(self.request("POST", "/backup", raw=b"{bad")[0], 400)

    def test_oversized_backup_is_413(self):
        self.start_backup()
        # Announce a body that is too large, without sending it. The server must refuse early.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest("POST", "/backup")
        conn.putheader("X-ULTRON-Token", TOKEN)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(server.MAX_BACKUP_BYTES + 10))
        conn.endheaders()
        resp = conn.getresponse()
        self.assertEqual(resp.status, 413)
        conn.close()


if __name__ == "__main__":
    unittest.main()
