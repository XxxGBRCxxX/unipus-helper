"""cookie_guard 的单测：过期判定只看 exp，不验签、不猜。"""
from __future__ import annotations

import base64
import json
import time
import unittest

from unipus_helper import cookie_guard


def make_jwt(payload: dict) -> str:
    def seg(obj) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return "%s.%s.%s" % (seg({"alg": "HS256", "typ": "JWT"}), seg(payload), "c2ln")


class DecodePayloadTests(unittest.TestCase):
    def test_reads_exp(self):
        token = make_jwt({"exp": 1_900_000_000, "uid": "u1"})
        data = cookie_guard.decode_jwt_payload(token)
        self.assertEqual(data["exp"], 1_900_000_000)
        self.assertEqual(data["uid"], "u1")

    def test_accepts_bearer_prefix(self):
        token = "Bearer " + make_jwt({"exp": 1})
        self.assertEqual(cookie_guard.decode_jwt_payload(token)["exp"], 1)

    def test_rejects_garbage(self):
        for bad in ("", None, "abc", "a.b", "a.b.c.d", "x.y.z"):
            self.assertIsNone(cookie_guard.decode_jwt_payload(bad))

    def test_payload_must_be_object(self):
        seg = base64.urlsafe_b64encode(b"[1,2]").decode().rstrip("=")
        self.assertIsNone(cookie_guard.decode_jwt_payload("a.%s.c" % seg))


class AsMapTests(unittest.TestCase):
    def test_list_of_dicts(self):
        self.assertEqual(cookie_guard.as_map([{"name": "a", "value": "1"}]), {"a": "1"})

    def test_dict_passthrough(self):
        self.assertEqual(cookie_guard.as_map({"a": "1"}), {"a": "1"})

    def test_json_text(self):
        self.assertEqual(cookie_guard.as_map('{"a":"1"}'), {"a": "1"})

    def test_skips_nameless(self):
        self.assertEqual(cookie_guard.as_map([{"value": "1"}, "x", None]), {})


class ExpiryTests(unittest.TestCase):
    NOW = 1_700_000_000.0

    def _state(self, token: str, now=None) -> dict:
        return cookie_guard.expiry_of({"X-Annotator-Auth-Token": token}, now=now or self.NOW)

    def test_ok_level(self):
        state = self._state(make_jwt({"exp": self.NOW + 3600}))
        self.assertEqual(state["level"], cookie_guard.LEVEL_OK)
        self.assertEqual(state["minutes_left"], 60.0)

    def test_expiring_level(self):
        state = self._state(make_jwt({"exp": self.NOW + 600}))
        self.assertEqual(state["level"], cookie_guard.LEVEL_EXPIRING)
        self.assertTrue(cookie_guard.needs_attention(state))

    def test_expired_level(self):
        state = self._state(make_jwt({"exp": self.NOW - 1}))
        self.assertEqual(state["level"], cookie_guard.LEVEL_EXPIRED)

    def test_unknown_without_jwt(self):
        state = cookie_guard.expiry_of({"token": "plain-value"}, now=self.NOW)
        self.assertEqual(state["level"], cookie_guard.LEVEL_UNKNOWN)
        self.assertIsNone(state["minutes_left"])
        self.assertFalse(cookie_guard.needs_attention(state))

    def test_empty_cookies(self):
        self.assertEqual(cookie_guard.expiry_of({}, now=self.NOW)["level"], cookie_guard.LEVEL_UNKNOWN)

    def test_exp_not_number(self):
        state = self._state(make_jwt({"exp": "tomorrow"}))
        self.assertEqual(state["level"], cookie_guard.LEVEL_UNKNOWN)

    def test_prefers_known_name_over_jwt_shaped(self):
        cookies = {
            "other": make_jwt({"exp": self.NOW - 10}),
            "token": make_jwt({"exp": self.NOW + 7200}),
        }
        state = cookie_guard.expiry_of(cookies, now=self.NOW)
        self.assertEqual(state["source"], "token")
        self.assertEqual(state["level"], cookie_guard.LEVEL_OK)


class DescribeTests(unittest.TestCase):
    def test_each_level_says_something_different(self):
        texts = set()
        for level in (cookie_guard.LEVEL_OK, cookie_guard.LEVEL_EXPIRING,
                      cookie_guard.LEVEL_EXPIRED, cookie_guard.LEVEL_UNKNOWN):
            text = cookie_guard.describe({"level": level, "minutes_left": 5})
            self.assertTrue(text)
            texts.add(text)
        self.assertEqual(len(texts), 4)

    def test_expired_tells_how_to_fix(self):
        text = cookie_guard.describe({"level": cookie_guard.LEVEL_EXPIRED})
        self.assertIn("cookie", text)
        self.assertIn("过期", text)


if __name__ == "__main__":
    unittest.main()
