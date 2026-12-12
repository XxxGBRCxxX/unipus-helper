# -*- coding: utf-8 -*-
"""``videotag``（视频打点协议直报）的纯逻辑单测。

实测依据见 ``protocol/刷课软件实测流量-20261212.md`` §3.2：官方 182 秒视频
11 帧、每帧 10 点、点距 1–3 秒、覆盖到 181。
"""

import json
import random
import unittest

from unipus_algorithm import videotag as vt


SRC = ("https://ucontent-ielts.unipus.cn/hls/video/aaa.mp4"
       "#duration=136.800000&size=609985904&name=abc.mp4")


class DurationTests(unittest.TestCase):

    def test_duration_from_src(self):
        self.assertEqual(vt.duration_of(SRC), 136.8)

    def test_duration_missing(self):
        self.assertEqual(vt.duration_of("https://x/y.mp4"), 0.0)
        self.assertEqual(vt.duration_of(""), 0.0)

    def test_duration_garbage(self):
        self.assertEqual(vt.duration_of("https://x/y.mp4#duration=abc"), 0.0)

    def test_source_field_rebuilds_fragment(self):
        got = vt.source_field("https://x/y.mp4", 182.0, 609985904, "a.mp4")
        self.assertEqual(got, "https://x/y.mp4#duration=182.000000&size=609985904&name=a.mp4")

    def test_source_field_without_duration_keeps_url(self):
        self.assertEqual(vt.source_field("https://x/y.mp4#duration=9", 0), "https://x/y.mp4")


class PlanPointsTests(unittest.TestCase):

    def test_covers_whole_duration(self):
        frames = vt.frames_for(182, rng=random.Random(1))
        flat = [p for f in frames for p in f]
        self.assertEqual(flat[0], 0)
        self.assertEqual(flat[-1], 181)
        self.assertEqual(vt.coverage(flat, 182), 1.0)

    def test_each_frame_has_at_most_ten_points(self):
        frames = vt.frames_for(300, rng=random.Random(2))
        self.assertTrue(all(1 <= len(f) <= 10 for f in frames))

    def test_points_are_monotonic_and_gap_bounded(self):
        frames = vt.frames_for(200, rng=random.Random(3))
        flat = [p for f in frames for p in f]
        self.assertEqual(flat, sorted(flat))
        gaps = [b - a for a, b in zip(flat, flat[1:])]
        self.assertTrue(all(1 <= g <= 3 for g in gaps[:-1]))

    def test_short_video_single_frame(self):
        frames = vt.frames_for(4, rng=random.Random(4))
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0][0], 0)
        self.assertEqual(frames[0][-1], 3)

    def test_zero_duration_returns_no_frames(self):
        self.assertEqual(vt.frames_for(0), [])
        self.assertEqual(vt.frames_for(-5), [])

    def test_fractional_duration_rounds_up(self):
        frames = vt.frames_for(10.2, rng=random.Random(5))
        self.assertEqual([p for f in frames for p in f][-1], 10)

    def test_start_offset(self):
        frames = vt.frames_for(100, rng=random.Random(6), start=60)
        flat = [p for f in frames for p in f]
        self.assertEqual(flat[0], 60)
        self.assertEqual(flat[-1], 99)

    def test_gap_one_is_dense(self):
        frames = vt.frames_for(15, rng=random.Random(7), gap=(1, 1))
        flat = [p for f in frames for p in f]
        self.assertEqual(flat, list(range(15)))
        self.assertEqual(len(frames), 2)


class PayloadTests(unittest.TestCase):

    def test_event_shape(self):
        ev = vt.event("oid", "c1", "n1", SRC, [0, 1, 2])
        self.assertEqual(ev["msgType"], "videotag")
        self.assertEqual(ev["appId"], "1")
        data = ev["eventList"][0]["data"]
        self.assertEqual(data["playPoint"], [0, 1, 2])
        self.assertEqual(data["props"], {"courseId": "c1", "taskId": "n1"})
        self.assertEqual(data["openId"], "oid")
        self.assertEqual(data["src"], SRC)

    def test_event_points_are_ints(self):
        ev = vt.event("o", "c", "n", SRC, [0.0, 1.9])
        self.assertEqual(ev["eventList"][0]["data"]["playPoint"], [0, 1])

    def test_packet_has_namespace_and_ack_id(self):
        pkt = vt.packet(3, vt.event("o", "c", "n", "s", [0]))
        self.assertTrue(pkt.startswith("42/ucourse_videotag,3["))
        body = json.loads(pkt.split(",", 1)[1][1:])
        self.assertEqual(body[0], "msg_ucourse_videotag")
        self.assertIsInstance(body[1], dict)

    def test_packet_is_ascii_safe_for_chinese(self):
        pkt = vt.packet(1, vt.event("o", "c", "n", SRC, [0]))
        self.assertNotIn("\n", pkt)
        self.assertIn("ucourse_videotag", pkt)

    def test_handshake(self):
        self.assertEqual(vt.handshake(), "40/ucourse_videotag,")

    def test_parse_sid(self):
        frame = '40/ucourse_videotag,{"sid":"1:abc:def"}'
        self.assertEqual(vt.parse_sid(frame), "1:abc:def")

    def test_parse_sid_garbage(self):
        self.assertEqual(vt.parse_sid("40/ucourse_videotag,"), "")
        self.assertEqual(vt.parse_sid(""), "")

    def test_ack_ok(self):
        self.assertTrue(vt.ack_ok('43/ucourse_videotag,0[{"code":0,"msg":"send kafka success!"}]'))
        self.assertFalse(vt.ack_ok('43/ucourse_videotag,0[{"code":500,"msg":"x"}]'))
        self.assertFalse(vt.ack_ok("40/ucourse_videotag,"))
        self.assertFalse(vt.ack_ok(""))


class VerifyTests(unittest.TestCase):

    def test_verify_ok(self):
        frames = vt.frames_for(182, rng=random.Random(8))
        ok, note = vt.verify(frames, 182)
        self.assertTrue(ok, note)
        self.assertIn("覆盖率", note)

    def test_verify_rejects_empty(self):
        ok, note = vt.verify([], 100)
        self.assertFalse(ok)
        self.assertIn("没有", note)

    def test_verify_rejects_overrun(self):
        ok, note = vt.verify([[0, 1, 500]], 100)
        self.assertFalse(ok)
        self.assertIn("片尾", note)

    def test_verify_rejects_empty_frame(self):
        ok, note = vt.verify([[0, 1], []], 10)
        self.assertFalse(ok)

    def test_verify_rejects_out_of_order(self):
        ok, note = vt.verify([[5, 3]], 10)
        self.assertFalse(ok)
        self.assertIn("单调", note)

    def test_verify_rejects_thin_coverage(self):
        ok, note = vt.verify([[0, 1, 2]], 100)
        self.assertFalse(ok)
        self.assertIn("覆盖率", note)

    def test_coverage_is_interval_based(self):
        # 点 0–2 覆盖 0..2、点 3 补到 4 ⇒ 整段 1.0
        self.assertEqual(vt.coverage([0, 1, 2, 3], 4), 1.0)
        self.assertEqual(vt.coverage([0], 4), 0.75)
        self.assertEqual(vt.coverage([], 4), 0.0)

    def test_coverage_ignores_out_of_range(self):
        self.assertEqual(vt.coverage([0, 1, 9], 4), 1.0)   # 9 越界被丢，0/1 已盖满 4 秒


class PlanAndPacingTests(unittest.TestCase):

    def test_plan_reports_ok(self):
        res = vt.plan(182, rng=random.Random(9))
        self.assertTrue(res["ok"], res["note"])
        self.assertEqual(res["coverage"], 1.0)
        self.assertTrue(res["frames"])

    def test_plan_on_zero_duration(self):
        res = vt.plan(0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["frames"], [])

    def test_pacing_seconds(self):
        frames = [[0, 1, 2], [3, 4]]
        self.assertEqual(vt.pacing_seconds(frames), 5.0)
        self.assertEqual(vt.pacing_seconds(frames, per_point=2), 10.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
