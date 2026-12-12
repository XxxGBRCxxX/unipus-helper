"""submit_ack 的用例：四种结局 + 三种输入形态 + 边界。"""

import json
import unittest

from unipus_algorithm import submit_ack


class ClassifyHonestCases(unittest.TestCase):
    def test_code_zero_is_success(self):
        ack = submit_ack.classify('{"code":0,"message":"成功","success":true}')
        self.assertEqual(ack.state, "ok")
        self.assertTrue(ack.ok)
        self.assertEqual(ack.code, 0)

    def test_600001_is_rate_limited_short_wait(self):
        ack = submit_ack.classify('{"code":600001,"msg":"您的操作过于频繁，请休息几分钟后再继续学习吧!"}')
        self.assertEqual(ack.state, "rate_limited")
        self.assertEqual(ack.code, 600001)
        self.assertEqual(submit_ack.wait_of(ack), 90.0)
        self.assertIn("没进去", ack.describe())

    def test_600002_is_rate_limited_longer_wait(self):
        ack = submit_ack.classify({"code": 600002, "msg": "操作过于频繁"})
        self.assertEqual(ack.state, "rate_limited")
        self.assertEqual(submit_ack.wait_of(ack), 180.0)

    def test_http_400_is_fatal_not_unknown(self):
        ack = submit_ack.classify("Bad Request", status=400)
        self.assertEqual(ack.state, "fatal")
        self.assertEqual(ack.code, 400)

    def test_http_401_says_relogin(self):
        ack = submit_ack.classify("", status=401)
        self.assertEqual(ack.state, "fatal")
        self.assertIn("登录", ack.message)

    def test_unknown_code_is_not_success(self):
        ack = submit_ack.classify('{"code":500103,"msg":"题目已过期"}')
        self.assertEqual(ack.state, "unknown")
        self.assertFalse(ack.ok)
        self.assertEqual(submit_ack.decide(ack, attempts=1), "give_up")

    def test_body_without_code_cannot_be_called_success(self):
        ack = submit_ack.classify('{"success":true}')
        self.assertEqual(ack.state, "unknown")
        self.assertIsNone(ack.code)
        self.assertIn("判断不了", ack.describe())

    def test_empty_body_is_unknown(self):
        ack = submit_ack.classify("")
        self.assertEqual(ack.state, "unknown")
        self.assertEqual(submit_ack.wait_of(ack), 0.0)


class InputShapes(unittest.TestCase):
    def test_bytes_body(self):
        ack = submit_ack.classify('{"code":0}'.encode("utf-8"))
        self.assertEqual(ack.state, "ok")

    def test_parsed_mapping_body(self):
        ack = submit_ack.classify({"code": "0", "msg": "ok"})
        self.assertEqual(ack.state, "ok")

    def test_text_envelope_not_valid_json_still_reads_code(self):
        ack = submit_ack.classify('{"code":600002,"msg":"操作过于频繁"')
        self.assertEqual(ack.state, "rate_limited")

    def test_gbk_bytes_do_not_crash(self):
        ack = submit_ack.classify('{"code":0,"msg":"成功"}'.encode("gbk"))
        self.assertEqual(ack.state, "ok")

    def test_list_payload_is_unknown(self):
        ack = submit_ack.classify(json.dumps([{"code": 0}]))
        self.assertEqual(ack.state, "unknown")


class DecideAndWait(unittest.TestCase):
    def test_retry_once_then_give_up(self):
        ack = submit_ack.classify('{"code":600002}')
        self.assertEqual(submit_ack.decide(ack, attempts=1), "retry")
        self.assertEqual(submit_ack.decide(ack, attempts=2), "give_up")

    def test_ok_never_retries(self):
        ack = submit_ack.classify('{"code":0}')
        self.assertEqual(submit_ack.decide(ack, attempts=1, max_attempts=5), "done")

    def test_wait_capped(self):
        ack = submit_ack.classify({"code": 600002})
        self.assertEqual(submit_ack.wait_of(ack, cap=60.0), 60.0)

    def test_non_rate_limit_waits_zero(self):
        self.assertEqual(submit_ack.wait_of(submit_ack.classify('{"code":0}')), 0.0)
        self.assertEqual(submit_ack.wait_of(submit_ack.classify("garbage")), 0.0)


if __name__ == "__main__":
    unittest.main()
