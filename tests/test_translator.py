import os
import unittest
from unittest import mock

import requests

from gamesub.config import AppConfig
from gamesub.providers import provider_preset, resolve_api_key
from gamesub.translator import (
    ClaudeTranslator,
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
        translator = OpenAICompatTranslator(
            config(engine="openai", model="qwen3.5:9b", openai_api_key="test-key"), session=session
        )
        self.assertEqual(translator.translate("Hello"), "你好")
        payload = session.calls[0][2]["json"]
        self.assertEqual(payload["reasoning_effort"], "none")

    def test_plain_model_has_no_reasoning_effort(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]})])
        translator = OpenAICompatTranslator(
            config(engine="openai", model="qwen2.5:1.5b", openai_api_key="test-key"), session=session
        )
        translator.translate("Hello")
        self.assertNotIn("reasoning_effort", session.calls[0][2]["json"])

    def test_openai_reasoning_model_uses_low_effort_when_thinking_off(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]})])
        translator = OpenAICompatTranslator(
            config(engine="openai", model="gpt-5-mini", openai_api_key="test-key"), session=session
        )
        translator.translate("Hello")
        payload = session.calls[0][2]["json"]
        self.assertEqual(payload["reasoning_effort"], "low")
        self.assertNotIn("temperature", payload)

    def test_openai_reasoning_model_uses_medium_effort_when_thinking_on(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]})])
        translator = OpenAICompatTranslator(
            config(
                engine="openai",
                model="gpt-5-mini",
                openai_api_key="test-key",
                thinking_mode="on",
            ),
            session=session,
        )
        translator.translate("Hello")
        self.assertEqual(session.calls[0][2]["json"]["reasoning_effort"], "medium")

    def test_local_openai_compat_allows_empty_key(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]})])
        translator = OpenAICompatTranslator(
            config(
                engine="openai",
                model="qwen2.5:1.5b",
                openai_base_url="http://127.0.0.1:11434/v1",
                openai_api_key="",
            ),
            session=session,
        )
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "", "GAMESUB_API_KEY": ""}, clear=False):
            self.assertEqual(translator.translate("Hello"), "你好")
        self.assertEqual(session.calls[0][2]["headers"]["Authorization"], "Bearer local")


class DeepSeekProviderTests(unittest.TestCase):
    def test_deepseek_disables_thinking_by_default(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "守住阵线！"}}]})])
        translator = OpenAICompatTranslator(
            config(engine="deepseek", model="deepseek-flash", openai_api_key="ds-key"), session=session
        )
        self.assertEqual(translator.translate("Hold the line!"), "守住阵线！")
        method, url, kwargs = session.calls[0]
        self.assertEqual(url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer ds-key")
        payload = kwargs["json"]
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["max_tokens"], 256)
        self.assertNotIn("enable_thinking", payload)

    def test_deepseek_thinking_on(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "守住阵线！"}}]})])
        translator = OpenAICompatTranslator(
            config(
                engine="deepseek",
                model="deepseek-flash",
                openai_api_key="ds-key",
                thinking_mode="on",
            ),
            session=session,
        )
        self.assertEqual(translator.translate("Hold the line!"), "守住阵线！")
        payload = session.calls[0][2]["json"]
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        self.assertGreaterEqual(payload["max_tokens"], 1024)

    def test_auto_mode_escalates_to_thinking_after_validation_failures(self):
        session = FakeSession(
            [
                FakeResponse(200, {"choices": [{"message": {"content": "Start"}}]}),
                FakeResponse(200, {"choices": [{"message": {"content": "Start"}}]}),
                FakeResponse(200, {"choices": [{"message": {"content": "Start"}}]}),
                FakeResponse(200, {"choices": [{"message": {"content": "开始游戏"}}]}),
            ]
        )
        translator = OpenAICompatTranslator(
            config(
                engine="deepseek",
                model="deepseek-flash",
                openai_api_key="ds-key",
                thinking_mode="auto",
            ),
            session=session,
        )
        self.assertEqual(translator.translate("Start"), "开始游戏")
        self.assertEqual(len(session.calls), 4)
        thinking_values = [
            call[2]["json"].get("thinking", {}).get("type") for call in session.calls
        ]
        self.assertEqual(thinking_values, ["disabled", "disabled", "disabled", "enabled"])

    def test_rejected_thinking_parameter_falls_back_without_it(self):
        session = FakeSession(
            [
                FakeResponse(
                    400,
                    {"error": {"message": "Unknown parameter: thinking"}},
                    text="Unknown parameter: thinking",
                ),
                FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]}),
            ]
        )
        translator = OpenAICompatTranslator(
            config(engine="deepseek", model="deepseek-flash", openai_api_key="ds-key"), session=session
        )
        self.assertEqual(translator.translate("Hello"), "你好")
        self.assertEqual(len(session.calls), 2)
        retry_payload = session.calls[1][2]["json"]
        self.assertNotIn("thinking", retry_payload)
        self.assertNotIn("reasoning_effort", retry_payload)

    def test_missing_api_key_gives_clear_hint(self):
        session = FakeSession([])
        translator = OpenAICompatTranslator(
            config(engine="deepseek", model="deepseek-flash", openai_api_key=""), session=session
        )
        with mock.patch.dict(
            os.environ,
            {"DEEPSEEK_API_KEY": "", "DS_API_KEY": "", "GAMESUB_API_KEY": ""},
            clear=False,
        ):
            with self.assertRaises(TranslationError) as ctx:
                translator.translate("Hello")
        self.assertIn("API Key", str(ctx.exception))
        self.assertEqual(session.calls, [])

    def test_list_models_deepseek(self):
        session = FakeSession(
            [
                FakeResponse(
                    200,
                    {
                        "data": [
                            {"id": "deepseek-v4-pro"},
                            {"id": "deepseek-flash"},
                        ]
                    },
                )
            ]
        )
        translator = OpenAICompatTranslator(
            config(engine="deepseek", model="deepseek-flash", openai_api_key="ds-key"), session=session
        )
        self.assertEqual(translator.list_models(), ["deepseek-flash", "deepseek-v4-pro"])
        self.assertEqual(session.calls[0][1], "https://api.deepseek.com/models")


class QwenProviderTests(unittest.TestCase):
    def test_qwen_disables_thinking_by_default(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]})])
        translator = OpenAICompatTranslator(
            config(engine="qwen", model="qwen-turbo", openai_api_key="qwen-key"), session=session
        )
        translator.translate("Hello")
        self.assertEqual(
            session.calls[0][1],
            "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        )
        payload = session.calls[0][2]["json"]
        self.assertIs(payload["enable_thinking"], False)
        self.assertEqual(payload["max_tokens"], 256)

    def test_qwen_thinking_on(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]})])
        translator = OpenAICompatTranslator(
            config(
                engine="qwen",
                model="qwen-plus",
                openai_api_key="qwen-key",
                thinking_mode="on",
            ),
            session=session,
        )
        translator.translate("Hello")
        payload = session.calls[0][2]["json"]
        self.assertIs(payload["enable_thinking"], True)
        self.assertGreaterEqual(payload["max_tokens"], 1024)


class ClaudeTranslatorTests(unittest.TestCase):
    def test_claude_request_format(self):
        session = FakeSession(
            [
                FakeResponse(
                    200,
                    {"content": [{"type": "text", "text": "你好"}]},
                )
            ]
        )
        translator = ClaudeTranslator(
            config(engine="claude", model="claude-haiku-4-5", openai_api_key="claude-key"),
            session=session,
        )
        self.assertEqual(translator.translate("Hello"), "你好")
        method, url, kwargs = session.calls[0]
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        headers = kwargs["headers"]
        self.assertEqual(headers["x-api-key"], "claude-key")
        self.assertEqual(headers["anthropic-version"], "2023-06-01")
        payload = kwargs["json"]
        self.assertEqual(payload["model"], "claude-haiku-4-5")
        self.assertEqual(payload["max_tokens"], 256)
        self.assertEqual(payload["messages"], [{"role": "user", "content": "Hello"}])
        self.assertIn("简体中文", payload["system"])
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["temperature"], 0)

    def test_claude_thinking_on(self):
        session = FakeSession(
            [FakeResponse(200, {"content": [{"type": "text", "text": "你好"}]})]
        )
        translator = ClaudeTranslator(
            config(
                engine="claude",
                model="claude-haiku-4-5",
                openai_api_key="claude-key",
                thinking_mode="on",
            ),
            session=session,
        )
        translator.translate("Hello")
        payload = session.calls[0][2]["json"]
        self.assertEqual(payload["thinking"], {"type": "enabled", "budget_tokens": 1024})
        self.assertGreaterEqual(payload["max_tokens"], 2048)
        self.assertNotIn("temperature", payload)

    def test_claude_ignores_thinking_blocks_in_response(self):
        session = FakeSession(
            [
                FakeResponse(
                    200,
                    {
                        "content": [
                            {"type": "thinking", "thinking": "some reasoning"},
                            {"type": "text", "text": "守住阵线！"},
                        ]
                    },
                )
            ]
        )
        translator = ClaudeTranslator(
            config(engine="claude", model="claude-haiku-4-5", openai_api_key="claude-key"),
            session=session,
        )
        self.assertEqual(translator.translate("Hold the line!"), "守住阵线！")

    def test_claude_thinking_disabled_rejected_falls_back(self):
        session = FakeSession(
            [
                FakeResponse(
                    400,
                    {"error": {"message": "thinking type disabled is not supported"}},
                    text="thinking type disabled is not supported",
                ),
                FakeResponse(200, {"content": [{"type": "text", "text": "你好"}]}),
            ]
        )
        translator = ClaudeTranslator(
            config(engine="claude", model="claude-3-5-haiku-latest", openai_api_key="claude-key"),
            session=session,
        )
        self.assertEqual(translator.translate("Hello"), "你好")
        retry_payload = session.calls[1][2]["json"]
        self.assertNotIn("thinking", retry_payload)
        self.assertEqual(retry_payload["temperature"], 0)

    def test_claude_list_models(self):
        session = FakeSession(
            [
                FakeResponse(
                    200,
                    {"data": [{"id": "claude-sonnet-4-5"}, {"id": "claude-haiku-4-5"}]},
                )
            ]
        )
        translator = ClaudeTranslator(
            config(engine="claude", model="claude-haiku-4-5", openai_api_key="claude-key"),
            session=session,
        )
        self.assertEqual(translator.list_models(), ["claude-haiku-4-5", "claude-sonnet-4-5"])
        self.assertEqual(session.calls[0][1], "https://api.anthropic.com/v1/models")


class ProviderConfigTests(unittest.TestCase):
    def test_env_key_fallback(self):
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "env-key"}, clear=False):
            self.assertEqual(resolve_api_key("deepseek", ""), "env-key")
            self.assertEqual(resolve_api_key("deepseek", "ui-key"), "ui-key")

    def test_placeholder_key_uses_env(self):
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "env-key"}, clear=False):
            self.assertEqual(resolve_api_key("deepseek", "ollama"), "env-key")

    def test_provider_presets_have_defaults(self):
        for engine in ("ollama", "deepseek", "qwen", "openai", "claude"):
            preset = provider_preset(engine)
            self.assertEqual(preset.engine, engine)
            self.assertTrue(preset.default_base_url)
            self.assertTrue(preset.default_model)

    def test_config_clamps_engine_and_thinking_mode(self):
        cfg = AppConfig(engine="unknown", thinking_mode="weird")
        cfg.clamp()
        self.assertEqual(cfg.engine, "ollama")
        self.assertEqual(cfg.thinking_mode, "off")
        cfg = AppConfig(engine="deepseek", thinking_mode="auto")
        cfg.clamp()
        self.assertEqual(cfg.engine, "deepseek")
        self.assertEqual(cfg.thinking_mode, "auto")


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
