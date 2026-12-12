"""submit_replay 的纯函数与 CLI 干跑测试（不发任何请求）。"""
from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import submit_replay  # noqa: E402


def make_jwt(exp: int) -> str:
    def seg(obj) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return "%s.%s.%s" % (seg({"alg": "none"}), seg({"exp": exp}), "sig")


class ApplyOverridesTests(unittest.TestCase):
    def test_replaces_top_level_ids(self):
        body = {"course": "old", "node": "oldnode", "submitType": 2, "quesDatas": []}
        out = submit_replay.apply_overrides(body, course="new", node="newnode")
        self.assertEqual(out["course"], "new")
        self.assertEqual(out["node"], "newnode")
        self.assertEqual(out["submitType"], 2)

    def test_keeps_nested_structure(self):
        body = {"quesDatas": [{"qid": "q1", "answer": {"children": [{"value": "A"}]}}]}
        out = submit_replay.apply_overrides(body, course="c", node="n")
        self.assertEqual(out["quesDatas"][0]["answer"]["children"][0]["value"], "A")

    def test_does_not_mutate_input(self):
        body = {"course": "old"}
        submit_replay.apply_overrides(body, course="new")
        self.assertEqual(body["course"], "old")

    def test_does_not_invent_missing_keys(self):
        out = submit_replay.apply_overrides({"course": "c"}, open_id="o1")
        self.assertNotIn("openId", out)
        self.assertNotIn("open_id", out)

    def test_open_id_overrides_when_present(self):
        out = submit_replay.apply_overrides({"openId": "old"}, open_id="new")
        self.assertEqual(out["openId"], "new")


class EmptyBodyTests(unittest.TestCase):
    def test_minimal_shape(self):
        body = submit_replay.empty_body("course-v1:x+y", "nodeid")
        self.assertEqual(body["submitType"], 2)
        self.assertEqual(body["quesDatas"], [])
        self.assertEqual(body["dur"], 0)
        self.assertNotIn("openId", body)

    def test_open_id_optional(self):
        self.assertEqual(submit_replay.empty_body("c", "n", "o1")["openId"], "o1")


class HeadersTests(unittest.TestCase):
    def test_drops_empty_values(self):
        header = submit_replay.headers_for({})
        self.assertIn("Content-Type", header)
        self.assertNotIn("X-Annotator-Auth-Token", header)

    def test_uses_cookie_token(self):
        header = submit_replay.headers_for({"X-Annotator-Auth-Token": "tk"}, open_id="o1")
        self.assertEqual(header["X-Annotator-Auth-Token"], "tk")


class DescribeAckTests(unittest.TestCase):
    def test_ok_with_progress(self):
        text = submit_replay.describe_ack({"code": 0, "data": {"state": {"state": 1}}})
        self.assertIn("成功", text)
        self.assertIn("0", text)

    def test_rate_limited(self):
        text = submit_replay.describe_ack({"code": 600001, "msg": "操作过于频繁"})
        self.assertIn("限流", text)
        self.assertIn("频繁", text)

    def test_unknown_code_still_explains(self):
        text = submit_replay.describe_ack({"code": 999999, "msg": "boom"})
        self.assertIn("999999", text)

    def test_garbage_payload(self):
        text = submit_replay.describe_ack("<html>500</html>", 500)
        self.assertTrue(text)


class CliTests(unittest.TestCase):
    def _cookies_file(self, exp_offset: int) -> str:
        import time
        token = make_jwt(int(time.time()) + exp_offset)
        rows = [{"name": "X-Annotator-Auth-Token", "value": token, "domain": ".unipus.cn"}]
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(rows, handle)
        handle.close()
        return handle.name

    def test_dry_run_does_not_send(self):
        path = self._cookies_file(3600)
        code = submit_replay.main(["--cookies", path, "--empty", "--course", "c", "--node", "n"])
        self.assertEqual(code, 0)

    def test_expired_cookie_refuses(self):
        path = self._cookies_file(-3600)
        code = submit_replay.main(["--cookies", path, "--empty", "--course", "c", "--node", "n"])
        self.assertEqual(code, 3)

    def test_missing_body_is_rejected(self):
        path = self._cookies_file(3600)
        code = submit_replay.main(["--cookies", path])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
