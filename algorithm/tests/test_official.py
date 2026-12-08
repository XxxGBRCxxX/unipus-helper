"""official 模块的回归测试：JWT 签名、密文解码、双因子对齐、缓存新鲜度。

对齐那几条是这一版最要紧的：上游按"游标 + 子项数一致"取答案，遇到同子项数的相邻大题
就会整块串位（选了 A 组的答案填 B 组）。这里把"能拒绝错位"写成断言。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from unipus_algorithm import aes_ecb
from unipus_algorithm import model
from unipus_algorithm import official


def _payload(token: str) -> dict:
    return official.jwt_payload(token)


def _fake_body(groups_values, k="20260101", code=0):
    """按"每个大题一双儿童项"的形态造回包。"""
    data = []
    for values in groups_values:
        children = []
        for value in values:
            children.append({"answers": value} if value else {})
        data.append({"answer": json.dumps({"children": children}, ensure_ascii=False)})
    return json.dumps({"code": code, "k": k, "data": data}, ensure_ascii=False)


def _groups():
    g0 = model.build_groups([
        model.Question(0, model.KIND_SINGLE, "What did she order?",
                       ["Apple pie", "Banana split"], group_index=0, slot=0),
        model.Question(1, model.KIND_SINGLE, "Which fruit is yellow?",
                       ["Cherry", "Banana"], group_index=0, slot=1),
    ])[0]
    g1 = model.build_groups([
        model.Question(2, model.KIND_FILL, "Fill in: I like ___ and ___.",
                       [], blanks=2, group_index=1, slot=0),
    ])[0]
    return [g0, g1]


class TestToken(unittest.TestCase):
    def test_header_and_claims(self):
        token = official.build_token("a" * 32)
        head, payload = token.split(".")[0], _payload(token)
        self.assertEqual(json.loads(official.b64url_decode(head))["alg"], "HS256")
        self.assertEqual(payload["open_id"], "a" * 32)
        self.assertEqual(payload["aud"], official.DEFAULT_AUDIENCE)
        self.assertEqual(payload["iss"], official.DEFAULT_ISSUER)
        self.assertFalse(payload["administrator"])

    def test_signature_verifies_with_secret(self):
        import hashlib
        import hmac

        token = official.build_token("b" * 32)
        signing_input, signature = token.rsplit(".", 1)
        expect = hmac.new(official.DEFAULT_SECRET.encode(), signing_input.encode(),
                          hashlib.sha256).digest()
        self.assertEqual(official.b64url_decode(signature), expect)

    def test_exp_is_one_year_ms(self):
        token = official.build_token("c" * 32, now_ms=1_700_000_000_000)
        self.assertEqual(_payload(token)["exp"], 1_700_000_000_000 + official.TOKEN_TTL_MS)

    def test_open_id_must_be_32_hex(self):
        self.assertEqual(official.normalize_open_id("A" * 32), "a" * 32)
        self.assertEqual(official.normalize_open_id("zz"), None)
        self.assertEqual(official.normalize_open_id(None), None)

    def test_open_id_from_cookie(self):
        token = official.build_token("d" * 32)
        self.assertEqual(official.open_id_from_cookie(token), "d" * 32)
        self.assertEqual(official.open_id_from_cookie("garbage"), None)


class TestUrls(unittest.TestCase):
    def test_path_and_url(self):
        self.assertEqual(official.answer_path("LS1", "2a2b"), "/course/api/v3/answer/LS1/2a2b/default")
        self.assertTrue(official.answer_url("LS1", "2a2b").startswith(official.DEFAULT_HOST))

    def test_parse_hash_style(self):
        url = ("https://ucontent.unipus.cn/_pc_default/LS123e5e00591f4/2a2ba18b28a9/courseware/x"
               "#/course-LS123e5e00591f4/u1g1/task")
        self.assertEqual(official.parse_player_url(url), ("LS123e5e00591f4", "2a2ba18b28a9"))

    def test_parse_plain_path_style(self):
        url = "https://ucontent.unipus.cn/_pc_default/LS123e5e00591f4/2a2ba18b28a9/courseware/x"
        self.assertEqual(official.parse_player_url(url), ("LS123e5e00591f4", "2a2ba18b28a9"))

    def test_parse_interface_url_style(self):
        """把「接口地址」直接当播放页地址传（无 course- 也无 _pc_default）也要认。

        上游 `unipus_helper.answer_api.parse_player_url` 认这一形态，本层不认就会让
        「答案接口取流」在部分页面上悄悄退化成没人用；判据见 `_looks_like_instance`。
        """
        url = "https://ucontent.unipus.cn/course/api/content/LS123e5e00591f4/2a2ba18b28a9/default/"
        self.assertEqual(official.parse_player_url(url), ("LS123e5e00591f4", "2a2ba18b28a9"))

    def test_looks_like_instance_rejects_task_id(self):
        """taskId 是纯十六进制，必须被排除；真实实例 id 是字母数字混排。"""
        self.assertTrue(official._looks_like_instance("LS123e5e00591f4"))
        self.assertFalse(official._looks_like_instance("2a2ba18b28a9"))
        self.assertFalse(official._looks_like_instance("default"))
        self.assertFalse(official._looks_like_instance("123"))
        self.assertFalse(official._looks_like_instance(""))

    def test_parse_missing_instance(self):
        with self.assertRaises(ValueError):
            official.parse_player_url("https://ucontent.unipus.cn/home")

    def test_parse_missing_task(self):
        with self.assertRaises(ValueError):
            official.parse_player_url("https://ucontent.unipus.cn/_pc_default/LSabc/courseware")


class TestDecode(unittest.TestCase):
    def test_double_encoded_children(self):
        item = {"answer": json.dumps({"children": [{"answers": ["A"]}, {"answers": ["Banana"]}]})}
        flat = official.decode_items([item])
        self.assertEqual([item.values for item in flat], [["A"], ["Banana"]])
        # is_choice 的判据是"值全是单个字母"：["B","C"] 也算选择题（多选），
        # 所以这里刻意用词形答案来验证"不是选择题"的那一支。
        self.assertTrue(flat[0].is_choice)
        self.assertFalse(flat[1].is_choice)

    def test_subjective_is_empty(self):
        flat = official.decode_items([{"answer": None}, {"answer": "not json"}])
        self.assertEqual(flat, [])

    def test_decrypt_items_roundtrip(self):
        container = [{"answer": json.dumps({"children": [{"answers": ["A"]}]})}]
        plain = json.dumps(container, ensure_ascii=False)
        cipher_text = aes_ecb.unipus_encrypt(plain, "20260101")
        flat = official.decrypt_items(cipher_text, "20260101")
        self.assertEqual(flat[0].values, ["A"])

    def test_decrypt_wrong_k_raises(self):
        cipher_text = aes_ecb.unipus_encrypt(json.dumps([{"a": 1}]), "20260101")
        with self.assertRaises(ValueError):
            official.decrypt_items(cipher_text, "20260102")


class TestAlignment(unittest.TestCase):
    def test_score_prefers_letters_for_choice(self):
        groups = _groups()
        good = [official.ChildAnswer(0, ["A"], True), official.ChildAnswer(1, ["B"], True)]
        bad = [official.ChildAnswer(0, ["apple"], False), official.ChildAnswer(1, ["pie"], False)]
        self.assertGreater(official.score_candidate(groups[0], good)[0],
                           official.score_candidate(groups[0], bad)[0])

    def test_align_rejects_wrong_count(self):
        groups = _groups()
        candidates = [[official.ChildAnswer(0, ["A"], True)]]
        results = official.align_page(groups, candidates)
        self.assertTrue(all(result is None or result.score < 0.72 for result in results))

    def test_align_maps_swapped_candidate_order(self):
        groups = _groups()
        letters = [official.ChildAnswer(0, ["A"], True), official.ChildAnswer(1, ["B"], True)]
        words = [official.ChildAnswer(0, ["apple"], False), official.ChildAnswer(1, ["pie"], False)]
        # 故意把"填空题的答案"排在前面，模拟上游游标串位的情形
        results = official.align_page(groups, [words, letters])
        self.assertEqual(results[0].candidate_index, 1)
        self.assertEqual(results[1].candidate_index, 0)
        self.assertGreater(results[1].score, 0.8)

    def test_align_uses_compatible_option_text(self):
        question = model.Question(0, model.KIND_SINGLE, "pick", ["Apple pie", "Banana"])
        group = model.AnswerGroup(0, [question])
        candidate = [official.ChildAnswer(0, ["apple"], False)]
        self.assertGreater(official.score_candidate(group, candidate)[0], 0 )

    def test_expand_slots(self):
        group = _groups()[1]
        # expand_slots 回的是"每个小问吃几个子项"的数组：多空填空 = [2]
        self.assertEqual(official.expand_slots(group), [2])


class TestCache(unittest.TestCase):
    def test_roundtrip_and_day_switch(self):
        clock = {"now": 1_700_000_000}
        cache = official.AnswerCache(None, clock=lambda: clock["now"])
        cache.put("LS1", "node1", "20260101",
                  [official.ChildAnswer(0, ["A"], True)])
        self.assertEqual([i.values for i in cache.get("LS1", "node1", "20260101")], [["A"]])
        # k 不同 => 不命中（k 按天轮换，旧明文可能已经作废）
        self.assertIsNone(cache.get("LS1", "node1", "20260102"))
        # 隔天 => 不命中
        clock["now"] += 3 * 86400
        self.assertIsNone(cache.get("LS1", "node1", "20260101"))

    def test_missing_key(self):
        cache = official.AnswerCache(None)
        self.assertIsNone(cache.get("nope", "nope", "20260101"))

    def test_file_roundtrip_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            cache = official.AnswerCache(path)
            cache.put("LS1", "n", "20260101", [official.ChildAnswer(0, ["B"], True)])
            cache.save()
            reloaded = official.AnswerCache(path)
            self.assertEqual([i.values for i in reloaded.get("LS1", "n", "20260101")], [["B"]])
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{ 坏 json")
            broken = official.AnswerCache(path)
            self.assertIsNone(broken.get("LS1", "n", "20260101"))
            self.assertTrue(broken.errors)


class TestProvider(unittest.TestCase):
    def _provider(self, body, groups=None, cache=None):
        seen = {}

        def transport(url, headers, timeout):
            seen["url"] = url
            seen["headers"] = headers
            return 200, body

        provider = official.OfficialAnswerProvider(
            groups or _groups(), open_id="e" * 32, transport=transport, cache=cache)
        return provider, seen

    def test_fetch_then_align(self):
        provider, seen = self._provider(_fake_body([[["A"], ["B"]], [["apple", "pie"]]]))
        result = provider.fetch("LS1", "node1")
        self.assertTrue(result.ok, result.message)
        # items 是"子项（ChildAnswer）"的个数：2 + 1 = 3，不是小题数 4
        self.assertEqual(len(provider.items), 3)
        self.assertIn("x-annotator-auth-token", seen["headers"])
        provider.align()
        self.assertEqual(provider.answers_for(0), [["A"], ["B"]])
        self.assertEqual(provider.answers_for(1), [["apple", "pie"]])
        self.assertIn("官方答案", provider.report())

    def test_fetch_error_code(self):
        provider, _ = self._provider(json.dumps({"code": 1001, "message": "x"}))
        result = provider.fetch("LS1", "node1")
        self.assertFalse(result.ok)
        self.assertIn("code=1001", result.message)  # 报错必须带上游给的原因码

    def test_bad_open_id(self):
        provider, _ = self._provider("{}")
        provider.open_id = ""
        result = provider.fetch("LS1", "node1")
        self.assertFalse(result.ok)
        self.assertIn("openId", result.message)

    def test_http_failure(self):
        def transport(url, headers, timeout):
            return 0, "timed out"

        provider = official.OfficialAnswerProvider(_groups(), open_id="f" * 32,
                                                  transport=transport)
        result = provider.fetch("LS1", "node1")
        self.assertFalse(result.ok)
        self.assertIn("没发出去", result.message)

    def test_missing_group_returns_empty(self):
        provider, _ = self._provider(_fake_body([[["A"]]]))
        provider.fetch("LS1", "node1")
        self.assertEqual(provider.answers_for(9), [])


if __name__ == "__main__":
    unittest.main()
