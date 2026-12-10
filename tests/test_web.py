import http.client
import tempfile
import threading
import unittest
from urllib.parse import urlencode

import _setup  # noqa: F401
from qcli import config, web


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        st = config.settings()
        cls.backend = web.Backend(st, {"tiny": {"name": "Tiny", "file": "none.gguf"}}, tempfile.mkdtemp())
        web.Handler.backend = cls.backend
        cls.httpd = web.ThreadingServer(("127.0.0.1", 0), web.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body, headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def login(self, key):
        r, _ = self.req("POST", "/login", urlencode({"key": key}),
                        {"Content-Type": "application/x-www-form-urlencoded"})
        return r

    def cookie(self):
        return {"Cookie": f"{web.COOKIE}={self.backend.session}"}

    def test_key_is_private_file(self):
        import os
        import stat
        self.assertEqual(stat.S_IMODE(os.stat(web.KEY_FILE).st_mode), 0o600)
        self.assertGreaterEqual(len(self.backend.key), 30)

    def test_signed_out(self):
        r, body = self.req("GET", "/")
        self.assertIn(b'name="key"', body)               # the sign-in page, not the app
        self.assertEqual(self.req("GET", "/api/info")[0].status, 401)
        self.assertEqual(self.req("GET", "/app.js")[0].status, 401)
        self.assertEqual(self.req("POST", "/api/chat", "{}", {"X-Q": "1"})[0].status, 401)

    def test_wrong_and_right_key(self):
        r = self.login("not-the-key")
        self.assertEqual(r.getheader("Location"), "/?wrong")
        self.assertIsNone(r.getheader("Set-Cookie"))
        r = self.login(self.backend.key)
        cookie = r.getheader("Set-Cookie")
        self.assertIn(self.backend.session, cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn(self.backend.key, cookie)

    def test_signed_in(self):
        r, body = self.req("GET", "/api/info", headers=self.cookie())
        self.assertEqual(r.status, 200)
        self.assertIn(b'"efforts"', body)
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))

    def test_api_posts_need_header(self):
        r, _ = self.req("POST", "/api/chat", "{}", self.cookie())
        self.assertEqual(r.status, 403)

    def test_bad_chat_rejected(self):
        h = {**self.cookie(), "X-Q": "1", "Content-Type": "application/json"}
        r, _ = self.req("POST", "/api/chat", '{"messages": [{"role": "user", "content": "hi"}]}', h)
        self.assertEqual(r.status, 400)   # model isn't downloaded in the test environment
        r, _ = self.req("POST", "/api/chat", "not json", h)
        self.assertEqual(r.status, 400)

    def test_static_cannot_escape(self):
        r, _ = self.req("GET", "/../web.py", headers=self.cookie())
        self.assertEqual(r.status, 404)

    def test_refuses_public_bind(self):
        for host in ("0.0.0.0", "::", "8.8.8.8"):
            with self.assertRaises(SystemExit):
                web.serve({}, {}, tempfile.mkdtemp(), [host], 0)


if __name__ == "__main__":
    unittest.main()
