import unittest

import requests

from gamesub.config import AppConfig
from gamesub.translator import (
    OllamaTranslator,
    OpenAICompatTranslator,
    TranslationCache,
    TranslationError,
    TranslationService,
    build_system_prompt,
    is_valid_translation,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text or str(self._payload)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def config(**overrides):
    cfg = AppConfig()
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


class OllamaTranslatorTests(unittest.TestCase):
    def test_translate_builds_native_chat_request(self):
        session = FakeSession([FakeResponse(200, {"message": {"content": '  "守住！增援马上到！" '}})])
        translator = OllamaTranslator(config(model="qwen2.5:1.5b", num_ctx=1024), session=session)
        result = translator.translate("Hold the line!")
        self.assertEqual(result, "守住！增援马上到！")
        method, url, kwargs = session.calls[0]
        self.assertEqual(url, "http://127.0.0.1:11434/api/chat")
        payload = kwargs["json"]
        self.assertEqual(payload["model"], "qwen2.5:1.5b")
        self.assertIs(payload["stream"], False)
        self.assertIs(payload["think"], False)
        self.assertEqual(payload["options"]["num_ctx"], 1024)
        self.assertEqual(payload["options"]["temperature"], 0)
        self.assertNotIn("num_gpu", payload["options"])

    def test_num_gpu_zero_is_sent(self):
        session = FakeSession([FakeResponse(200, {"message": {"content": "你好"}})])
        translator = OllamaTranslator(config(num_gpu=0), session=session)
        translator.translate("Hello")
        self.assertEqual(session.calls[0][2]["json"]["options"]["num_gpu"], 0)

    def test_retries_without_think_when_model_rejects_it(self):
        session = FakeSession(
            [
                FakeResponse(400, {"error": "model does not support thinking"}, text="model does not support thinking"),
                FakeResponse(200, {"message": {"content": "你好"}}),
                FakeResponse(200, {"message": {"content": "再见"}}),
            ]
        )
        translator = OllamaTranslator(config(), session=session)
        self.assertEqual(translator.translate("Hello"), "你好")
        self.assertNotIn("think", session.calls[1][2]["json"])
        self.assertEqual(translator.translate("Bye"), "再见")
        self.assertNotIn("think", session.calls[2][2]["json"])

    def test_model_not_found_hint(self):
        session = FakeSession([FakeResponse(404, {"error": "model 'x' not found"})])
        translator = OllamaTranslator(config(model="x"), session=session)
        with self.assertRaises(TranslationError) as ctx:
            translator.translate("Hello")
        self.assertIn("ollama pull x", str(ctx.exception))

    def test_connection_error(self):
        session = FakeSession([requests.ConnectionError("refused")])
        translator = OllamaTranslator(config(), session=session)
        with self.assertRaises(TranslationError) as ctx:
            translator.translate("Hello")
        self.assertIn("Ollama", str(ctx.exception))

    def test_list_models(self):
        session = FakeSession([FakeResponse(200, {"models": [{"name": "qwen2.5:1.5b"}, {"name": "qwen2.5:3b"}]})])
        translator = OllamaTranslator(config(), session=session)
        self.assertEqual(translator.list_models(), ["qwen2.5:1.5b", "qwen2.5:3b"])

    def test_english_copy_retries_with_strict_prompt(self):
        session = FakeSession(
            [
                FakeResponse(200, {"message": {"content": "Start"}}),
                FakeResponse(200, {"message": {"content": "开始游戏"}}),
            ]
        )
        translator = OllamaTranslator(config(), session=session)
        self.assertEqual(translator.translate("Start"), "开始游戏")
        self.assertEqual(len(session.calls), 2)
        first_prompt = session.calls[0][2]["json"]["messages"][0]["content"]
        second_prompt = session.calls[1][2]["json"]["messages"][0]["content"]
        self.assertNotIn("绝对不能照抄", first_prompt)
        self.assertIn("绝对不能照抄", second_prompt)

    def test_raises_when_model_keeps_english_output(self):
        session = FakeSession(
            [
                FakeResponse(200, {"message": {"content": "Start"}}),
                FakeResponse(200, {"message": {"content": "Start"}}),
                FakeResponse(200, {"message": {"content": "Start"}}),
            ]
        )
        translator = OllamaTranslator(config(), session=session)
        with self.assertRaises(TranslationError) as ctx:
            translator.translate("Start")
        self.assertIn("目标语言", str(ctx.exception))
        self.assertEqual(len(session.calls), 3)

    def test_falls_back_to_simple_prompt_when_strict_still_english(self):
        session = FakeSession(
            [
                FakeResponse(200, {"message": {"content": "G-Geez! This is important."}}),
                FakeResponse(200, {"message": {"content": "Geez! This is important."}}),
                FakeResponse(200, {"message": {"content": "哎呀！这很重要。"}}),
            ]
        )
        translator = OllamaTranslator(config(), session=session)
        self.assertEqual(translator.translate("G-Geez! This is important."), "哎呀！这很重要。")
        self.assertEqual(len(session.calls), 3)
        third_prompt = session.calls[2][2]["json"]["messages"][0]["content"]
        self.assertIn("把下面的", third_prompt)

    def test_is_valid_translation(self):
        self.assertTrue(is_valid_translation("Start", "开始游戏", "zh-CN"))
        self.assertTrue(is_valid_translation("Start", "开始 Start", "zh-CN"))
        self.assertFalse(is_valid_translation("Start", "Start", "zh-CN"))
        self.assertFalse(is_valid_translation("Hold the line!", "Hold the line!", "zh-CN"))
        self.assertTrue(is_valid_translation("Hold the line!", "守住防线", "zh-CN"))
        self.assertTrue(is_valid_translation("こんにちは", "你好", "zh-CN"))
        self.assertTrue(is_valid_translation("你好", "Hello", "en"))


class OpenAICompatTests(unittest.TestCase):
    def test_qwen35_disables_reasoning(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]})])
        translator = OpenAICompatTranslator(config(engine="openai", model="qwen3.5:9b"), session=session)
        self.assertEqual(translator.translate("Hello"), "你好")
        payload = session.calls[0][2]["json"]
        self.assertEqual(payload["reasoning_effort"], "none")

    def test_plain_model_has_no_reasoning_effort(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]})])
        translator = OpenAICompatTranslator(config(engine="openai", model="qwen2.5:1.5b"), session=session)
        translator.translate("Hello")
        self.assertNotIn("reasoning_effort", session.calls[0][2]["json"])


class CacheAndServiceTests(unittest.TestCase):
    def test_cache_hit_skips_second_request(self):
        session = FakeSession([FakeResponse(200, {"message": {"content": "守住！"}})])
        translator = OllamaTranslator(config(), session=session)
        service = TranslationService(config(), cache=TranslationCache())
        service.translator = translator
        first, cached_first, _ = service.translate("Hold the line!")
        second, cached_second, _ = service.translate("hold the line")
        self.assertEqual(first, "守住！")
        self.assertEqual(second, "守住！")
        self.assertFalse(cached_first)
        self.assertTrue(cached_second)
        self.assertEqual(len(session.calls), 1)

    def test_system_prompt_mentions_target(self):
        prompt = build_system_prompt("en", "zh-CN")
        self.assertIn("英语", prompt)
        self.assertIn("简体中文", prompt)
        self.assertIn("只输出译文", prompt)


if __name__ == "__main__":
    unittest.main()
