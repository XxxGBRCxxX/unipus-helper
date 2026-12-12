"""``protocol`` 的离线契约测试：假传输层喂回包，绝不联网。"""

import json
import unittest

from unipus_algorithm import protocol as P
from unipus_algorithm.aes_ecb import unipus_encrypt

OPEN_ID = "8813192a160045e4a57736734ab68cc8"
COURSE = "course-v2:754dceb06012d9a+nhce_4_vls_1+20240205"
NODE = "708166999002915"


class FakeTransport(P.Transport):
    def __init__(self, routes):
        self.routes = routes          # (method, path_substr) -> (status, text) 或 callable
        self.calls = []

    def request(self, method, url, headers, body=None):
        self.calls.append({"method": method, "url": url, "headers": headers,
                           "body": body})
        for (m, frag), value in self.routes.items():
            if m == method and frag in url:
                if callable(value):
                    return value(url, headers, body)
                return value
        return 404, '{"code":404,"msg":"no route"}'


def client(routes, **kwargs):
    t = FakeTransport(routes)
    return P.UnipusProtocol({"jwt": "JWT-VALUE", "SESSION": "s1"}, OPEN_ID,
                            transport=t, **kwargs), t


class TestToken(unittest.TestCase):
    def test_token_has_three_parts(self):
        token = P.build_annotator_token(OPEN_ID, now_ms=1797044850000)
        parts = token.split(".")
        self.assertEqual(len(parts), 3)

    def test_token_payload_carries_iss_and_open_id(self):
        import base64

        token = P.build_annotator_token(OPEN_ID, now_ms=1797044850000)
        pad = "=" * (-len(token.split(".")[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + pad))
        self.assertEqual(payload["iss"], P.ANNOTATOR_ISS)
        self.assertEqual(payload["open_id"].lower(), OPEN_ID)

    def test_bad_open_id_raises(self):
        with self.assertRaises(P.UnipusError):
            P.build_annotator_token("not-hex")

    def test_signature_depends_on_secret(self):
        a = P.build_annotator_token(OPEN_ID, now_ms=1)
        b = P.build_annotator_token(OPEN_ID, now_ms=1, secret="x" * 40)
        self.assertNotEqual(a, b)


class TestHeaders(unittest.TestCase):
    def test_headers_carry_both_tokens(self):
        c, _ = client({})
        head = c.headers()
        self.assertEqual(head["Authorization"], "JWT-VALUE")
        self.assertIn("x-annotator-auth-token", head)
        self.assertEqual(head["X-Requested-With"], "XMLHttpRequest")

    def test_headers_without_jwt_cookie_omit_authorization(self):
        c = P.UnipusProtocol({}, OPEN_ID, transport=FakeTransport({}))
        self.assertNotIn("Authorization", c.headers())


class TestContent(unittest.TestCase):
    def test_plain_content_is_returned(self):
        body = json.dumps({"code": 0, "content": json.dumps({"id": "g1"}), "k": "20261212"})
        c, t = client({("GET", "/v3/content/"): (200, body)})
        got = c.content(COURSE, NODE, k="20261212")
        self.assertEqual(got["id"], "g1")
        # k 参与 URL
        self.assertIn("k=20261212", t.calls[0]["url"])

    def test_encrypted_content_is_decrypted(self):
        plain = json.dumps({"id": "g2", "children": []}, ensure_ascii=False)
        cipher = unipus_encrypt(plain, "20261212")
        body = json.dumps({"code": 0, "content": cipher, "k": "20261212"})
        c, _ = client({("GET", "/v3/content/"): (200, body)})
        self.assertEqual(c.content(COURSE, NODE, k="20261212")["id"], "g2")

    def test_empty_content_raises_with_hint(self):
        body = json.dumps({"code": 1, "content": "", "k": ""})
        c, _ = client({("GET", "/v3/content/"): (200, body)})
        with self.assertRaises(P.UnipusError) as ctx:
            c.content(COURSE, NODE)
        self.assertIn("token", str(ctx.exception))

    def test_http_400_becomes_unipus_error(self):
        c, _ = client({("GET", "/v3/content/"): (400, '{"code":400,"msg":"bad"}')})
        with self.assertRaises(P.UnipusError) as ctx:
            c.content(COURSE, NODE)
        self.assertEqual(ctx.exception.status, 400)

    def test_k_defaults_to_local_today(self):
        import time

        c, t = client({("GET", "/v3/content/"): (200, json.dumps({"code": 0, "content": "{}"}))})
        c.content(COURSE, NODE)
        self.assertIn("k=" + time.strftime("%Y%m%d"), t.calls[0]["url"])


class TestAnswers(unittest.TestCase):
    def test_answers_map_forms(self):
        self.assertEqual(P.parse_answers({"answers": {"q1": ["A"]}}), {"q1": ["A"]})
        self.assertEqual(
            P.parse_answers({"data": {"answer": json.dumps({"q2": ["A", "C"]})}}),
            {"q2": ["A", "C"]},
        )
        self.assertEqual(P.parse_answers({"answer": {"q3": "A,C"}}), {"q3": ["A", "C"]})

    def test_unknown_shape_returns_empty(self):
        self.assertEqual(P.parse_answers({"code": 0}), {})
        self.assertEqual(P.parse_answers("nonsense"), {})

    def test_answers_call_hits_answer_path(self):
        c, t = client({("GET", "/v3/answer/"): (200, json.dumps({"answers": {"q1": ["B"]}}))})
        self.assertEqual(c.answers(COURSE, NODE), {"q1": ["B"]})
        self.assertIn("/v3/answer/", t.calls[0]["url"])
        self.assertIn(NODE, t.calls[0]["url"])


class TestProgressAndSubmit(unittest.TestCase):
    def test_progress_path_contains_open_id(self):
        c, t = client({("GET", "/v2/course_progress/"): (200, '{"code":0,"progress":1}')})
        c.progress(COURSE, NODE)
        self.assertIn(OPEN_ID, t.calls[0]["url"])

    def test_submit_legacy_posts_json_body(self):
        c, t = client({("POST", "/v3/submit/"): (200, '{"code":600001,"msg":"too many"}')})
        body = P.build_legacy_submit([("q1", ["A"])])
        raw = c.submit_legacy(COURSE, NODE, body)
        self.assertEqual(raw["code"], 600001)
        sent = json.loads(t.calls[0]["body"].decode("utf-8"))
        self.assertEqual(sent["quesDatas"][0]["quesId"], "q1")
        self.assertTrue(sent["quesDatas"][0]["isDone"])

    def test_submit_ack_classifies_rate_limit(self):
        c, _ = client({})
        ack = c.submit_ack({"code": 600002, "msg": "too many"}, 200)
        self.assertEqual(ack["verdict"], "rate_limited")


class TestLegacyBody(unittest.TestCase):
    def test_children_are_values(self):
        body = P.build_legacy_submit([("q1", ["A", "C"])], comment="ok")
        children = body["quesDatas"][0]["content"]["children"]
        self.assertEqual([c["value"] for c in children], ["A", "C"])
        self.assertTrue(all(c["isDone"] for c in children))
        self.assertEqual(body["thirdPartyJudges"][0]["score"], 100)

    def test_empty_answers_are_dropped(self):
        body = P.build_legacy_submit([("q1", ["", "A"])])
        self.assertEqual([c["value"] for c in body["quesDatas"][0]["content"]["children"]], ["A"])

    def test_course_with_colon_is_kept_verbatim(self):
        # 实测：路径里 course-v2:... 的冒号与加号**不编码**，平台按原文匹配
        c, t = client({("POST", "/v3/submit/"): (200, "{}")})
        c.submit_legacy(COURSE, NODE, {})
        self.assertIn("course-v2:754dceb06012d9a+nhce_4_vls_1+20240205", t.calls[0]["url"])


if __name__ == "__main__":
    unittest.main()
