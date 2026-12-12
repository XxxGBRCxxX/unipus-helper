"""2026-12-12 真账号抓包回填：提交回包结构与节流底盘都钉在这里。

数据来源：`_work/capture_submit.jsonl`（CDP 挂在应用自己的 Edge 上抓到，
真账号、真提交、HTTP 200）。三段回包逐字抄进来，改实现若与现场不符就会红。
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import unipus_algorithm as pkg  # noqa: E402
from unipus_algorithm import model  # noqa: E402
from unipus_algorithm.submit_ack import classify, progress  # noqa: E402
from unipus_algorithm.submit_pacer import DEFAULT_INTERVAL, KIND_INTERVALS  # noqa: E402

#: 真回包：fill 型答案提交成功（group 70bb13785012ab2）
FILL_OK = json.dumps({
    "code": 0,
    "message": "成功",
    "data": {
        "analysis": "unipus.8853eaf764f994a5" + "0" * 60,
        "course_id": "course-v2:754dceb06012d9a+nhce_4_vls_1+20240205",
        "dayKey": "",
        "group_id": "70bb13785012ab2",
        "record_grade": None,
        "state": {"expired": False, "lastSubmit": 1797019631, "not_start": False,
                  "real_score_pct": 1, "score": [0, 0, 0, 0, 0], "score_avg": 0,
                  "score_pct": 0, "state": 1},
        "strategy": {"endTime": 1798991999, "record_every_submit": False,
                     "record_max_submit": False, "required": True,
                     "startTime": 1791388800, "task_mini_score_pct": 0},
        "strategyId": 4788757,
        "user_id": 23623352,
        "version": "1797048431",
    },
})

#: 真回包：空提交（submitType=2 心跳）也是 code 0，但没有 analysis
PING_OK = json.dumps({
    "code": 0,
    "message": "成功",
    "data": {"analysis": "", "group_id": "70bb13784122ab2", "dayKey": "",
             "state": {"expired": False, "lastSubmit": None, "not_start": None,
                       "real_score_pct": 0, "score": 0, "score_avg": 0,
                       "score_pct": 0, "state": 1},
             "strategy": {"endTime": 1798991999, "record_every_submit": False,
                          "record_max_submit": False, "required": True,
                          "startTime": 1791388800, "task_mini_score_pct": 0},
             "version": "1797048414"},
})

#: 真回包：同一台机器连打之后被限流（应用自己的单选提交就撞上了这个）
RATE_600002 = '{"code": 600002, "msg":"您的操作过于频繁，请休息几分钟后再继续学习吧!"}'

#: 真回包：打错路径时 nginx 静态处理器回的 405（**不是**接口的答复）
NGINX_405 = ("<html>\r\n<head><title>405 Not Allowed</title></head>\r\n"
             "<body bgcolor=\"white\">\r\n<center><h1>405 Not Allowed</h1></center>\r\n"
             "<hr><center>nginx</center>\r\n</body>\r\n</html>\r\n")


class RealAckTests(unittest.TestCase):
    def test_fill_ok_is_ok(self):
        ack = classify(FILL_OK, 200)
        self.assertEqual(ack.state, "ok")
        self.assertEqual(ack.code, 0)
        self.assertEqual(ack.message, "成功")
        self.assertTrue(ack.ok)

    def test_fill_ok_progress(self):
        got = progress(FILL_OK)
        self.assertIsNotNone(got)
        self.assertEqual(got.state, 1)
        self.assertTrue(got.graded)
        self.assertEqual(got.score_pct, 0.0)
        self.assertEqual(got.real_score_pct, 1.0)
        self.assertIs(got.required, True)
        self.assertEqual(got.version, "1797048431")
        self.assertEqual(got.last_submit, 1797019631)
        self.assertIs(got.expired, False)

    def test_ping_ok_is_ok_but_ungraded(self):
        ack = classify(PING_OK, 200)
        self.assertEqual(ack.state, "ok")
        got = progress(PING_OK)
        self.assertIsNotNone(got)
        self.assertFalse(got.graded)
        self.assertEqual(got.state, 1)

    def test_rate_limit_reads_msg_key(self):
        ack = classify(RATE_600002, 200)
        self.assertEqual(ack.state, "rate_limited")
        self.assertEqual(ack.code, 600002)
        self.assertIn("过于频繁", ack.message)
        self.assertEqual(ack.retry_after, 180.0)
        self.assertTrue(ack.retryable)

    def test_nginx_405_is_fatal_not_unknown(self):
        ack = classify(NGINX_405, 405)
        self.assertEqual(ack.state, "fatal")
        self.assertIn("405", ack.message)

    def test_200_but_html_is_unknown(self):
        ack = classify(NGINX_405, 200)
        self.assertEqual(ack.state, "unknown")

    def test_progress_none_when_not_success(self):
        self.assertIsNone(progress(RATE_600002))
        self.assertIsNone(progress("not json"))
        self.assertIsNone(progress(None))


class MeasuredIntervalTests(unittest.TestCase):
    """实测底盘：fill 型 22.6s → 24s；每个 model.KIND_* 都必须查得到。"""

    def test_every_model_kind_has_interval(self):
        kinds = [getattr(model, name) for name in dir(model) if name.startswith("KIND_")]
        self.assertGreaterEqual(len(kinds), 10)
        for kind in kinds:
            self.assertIn(kind, KIND_INTERVALS, f"{kind} 没有底盘间隔，会静默落到默认值")

    def test_fill_measured(self):
        self.assertEqual(KIND_INTERVALS["fill"], 24.0)
        self.assertEqual(KIND_INTERVALS["banked"], 24.0)

    def test_alias_kept(self):
        self.assertEqual(KIND_INTERVALS["discussion"], KIND_INTERVALS["short"])
        self.assertEqual(KIND_INTERVALS["choice"], KIND_INTERVALS["single"])

    def test_default_is_not_faster_than_measured(self):
        self.assertGreaterEqual(DEFAULT_INTERVAL, 22.0)


class ProtocolAckShapeTests(unittest.TestCase):
    def test_ack_carries_progress_fields(self):
        from unipus_algorithm import protocol

        got = protocol.UnipusProtocol({}, "8813192a160045e4a57736734ab68cc8").submit_ack(FILL_OK, 200)
        self.assertEqual(got["verdict"], "ok")
        self.assertEqual(got["state"], 1)
        self.assertTrue(got["graded"])
        self.assertEqual(got["score_pct"], 0.0)

    def test_ack_rate_limited_fields(self):
        from unipus_algorithm import protocol

        got = protocol.UnipusProtocol({}, "8813192a160045e4a57736734ab68cc8").submit_ack(RATE_600002, 200)
        self.assertEqual(got["verdict"], "rate_limited")
        self.assertEqual(got["retry_after"], 180.0)
        self.assertIsNone(got["state"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

class PackageSurfaceTests(unittest.TestCase):
    """整包导出的门面：MISSING 必须为空、progress 必须是个函数。

    ``progress`` 曾被误加进 ``__init__._CORE``（当成模块名），源码树里因为
    ``submit_ack.progress`` 存在而看不出问题，**打包版直接报「算法包不完整：
    progress 缺失」并整层降级**（2026-12-12 打包自检抓到）。这条钉住它。
    """

    def test_missing_is_empty(self):
        self.assertEqual(pkg.MISSING, {})

    def test_progress_is_callable(self):
        self.assertTrue(callable(pkg.progress))
        self.assertEqual(pkg.progress(FILL_OK).state, 1)

    def test_core_modules_are_modules(self):
        for name in pkg._CORE:
            obj = getattr(pkg, name)
            self.assertIsNotNone(obj, name)
            self.assertTrue(hasattr(obj, "__name__"))
