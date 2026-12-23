import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from gamesub.config import AppConfig
from gamesub.providers import (
    api_provider_preset,
    provider_preset,
    resolve_api_credentials,
    resolve_api_key,
)
from gamesub.translator import (
    BaiduTranslator,
    ClaudeTranslator,
    HybridTranslator,
    OllamaTranslator,
    OpenAICompatTranslator,
    TencentTranslator,
    TermCache,
    TranslationCache,
    TranslationError,
    TranslationService,
    _is_term_like,
    _tencent_authorization,
    build_system_prompt,
    create_translator,
    is_legacy_term_prefix,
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

    def test_config_clamps_channel_and_api_fields(self):
        cfg = AppConfig(
            channel_mode="weird",
            api_provider="nope",
            hybrid_short_route="x",
            api_qps=999,
            hybrid_threshold=1,
        )
        cfg.clamp()
        self.assertEqual(cfg.channel_mode, "ai")
        self.assertEqual(cfg.api_provider, "tencent")
        self.assertEqual(cfg.hybrid_short_route, "api")
        self.assertEqual(cfg.api_qps, 50.0)
        self.assertEqual(cfg.hybrid_threshold, 4)

    def test_default_clear_after_survives_clamp(self):
        cfg = AppConfig()
        cfg.clamp()
        self.assertAlmostEqual(cfg.clear_after_s, 0.25)

    def test_cache_and_context_defaults_and_clamp(self):
        cfg = AppConfig()
        self.assertTrue(cfg.term_cache_enabled)
        self.assertFalse(cfg.context_enabled)
        self.assertEqual(cfg.context_turns, 3)
        self.assertEqual(cfg.term_cache_max_entries, 300)
        cfg = AppConfig(term_cache_max_entries=5, context_turns=99)
        cfg.clamp()
        self.assertEqual(cfg.term_cache_max_entries, 20)
        self.assertEqual(cfg.context_turns, 8)
        cfg = AppConfig(context_turns=0)
        cfg.clamp()
        self.assertEqual(cfg.context_turns, 1)

    def test_api_provider_presets_have_defaults(self):
        for provider in ("tencent", "baidu"):
            preset = api_provider_preset(provider)
            self.assertEqual(preset.provider, provider)
            self.assertTrue(preset.label)
            self.assertTrue(preset.id_label)
            self.assertTrue(preset.key_label)
            self.assertTrue(preset.env_vars_id)
            self.assertTrue(preset.env_vars_key)
            self.assertTrue(preset.free_hint)

    def test_api_credentials_env_fallback(self):
        with mock.patch.dict(
            os.environ,
            {"TENCENTCLOUD_SECRET_ID": "id-env", "TENCENTCLOUD_SECRET_KEY": "key-env"},
            clear=False,
        ):
            self.assertEqual(resolve_api_credentials("tencent", "", ""), ("id-env", "key-env"))
            self.assertEqual(resolve_api_credentials("tencent", "ui-id", "ui-key"), ("ui-id", "ui-key"))
        with mock.patch.dict(
            os.environ,
            {"BAIDU_TRANSLATE_APP_ID": "app-env", "BAIDU_TRANSLATE_KEY": "baidu-env-key"},
            clear=False,
        ):
            self.assertEqual(resolve_api_credentials("baidu", "", ""), ("app-env", "baidu-env-key"))


class TencentTranslatorTests(unittest.TestCase):
    def test_request_headers_payload_and_response(self):
        session = FakeSession(
            [FakeResponse(200, {"Response": {"TargetText": "守住阵线！", "RequestId": "req-1"}})]
        )
        cfg = config(
            channel_mode="api",
            api_provider="tencent",
            tencent_secret_id="AKIDtest",
            tencent_secret_key="secret-key",
            tencent_region="ap-guangzhou",
            api_qps=20,
        )
        translator = TencentTranslator(cfg, session=session)
        self.assertEqual(translator.translate("Hold the line!"), "守住阵线！")
        method, url, kwargs = session.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://tmt.tencentcloudapi.com")
        headers = kwargs["headers"]
        self.assertEqual(headers["X-TC-Action"], "TextTranslate")
        self.assertEqual(headers["X-TC-Version"], "2018-03-21")
        self.assertEqual(headers["X-TC-Region"], "ap-guangzhou")
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertTrue(
            headers["Authorization"].startswith("TC3-HMAC-SHA256 Credential=AKIDtest/")
        )
        self.assertIn("SignedHeaders=content-type;host;x-tc-action", headers["Authorization"])
        body = json.loads(kwargs["data"].decode("utf-8"))
        self.assertEqual(
            body,
            {"SourceText": "Hold the line!", "Source": "en", "Target": "zh", "ProjectId": 0},
        )

    def test_authorization_format_and_date(self):
        auth = _tencent_authorization(
            "AKID",
            "KEY",
            host="tmt.tencentcloudapi.com",
            service="tmt",
            action="TextTranslate",
            payload=b"{}",
            timestamp=1700000000,
        )
        self.assertRegex(
            auth,
            r"^TC3-HMAC-SHA256 Credential=AKID/2023-11-14/tmt/tc3_request, "
            r"SignedHeaders=content-type;host;x-tc-action, Signature=[0-9a-f]{64}$",
        )

    def test_error_maps_to_friendly_message(self):
        session = FakeSession(
            [
                FakeResponse(
                    200,
                    {"Response": {"Error": {"Code": "AuthFailure.SignatureFailure", "Message": "bad sign"}}},
                )
            ]
        )
        cfg = config(
            api_provider="tencent",
            tencent_secret_id="AKIDtest",
            tencent_secret_key="wrong",
            api_qps=20,
        )
        translator = TencentTranslator(cfg, session=session)
        with self.assertRaises(TranslationError) as ctx:
            translator.translate("Hello")
        self.assertIn("SecretId / SecretKey", str(ctx.exception))

    def test_missing_credentials_hint(self):
        env_blank = {
            "TENCENTCLOUD_SECRET_ID": "",
            "TENCENT_SECRET_ID": "",
            "TENCENTCLOUD_SECRET_KEY": "",
            "TENCENT_SECRET_KEY": "",
        }
        with mock.patch.dict(os.environ, env_blank, clear=False):
            translator = TencentTranslator(config(api_provider="tencent"), session=FakeSession([]))
            with self.assertRaises(TranslationError) as ctx:
                translator.translate("Hello")
        self.assertIn("SecretId", str(ctx.exception))
        self.assertIn("SecretKey", str(ctx.exception))

    def test_invalid_target_language_output_is_rejected_without_retry(self):
        session = FakeSession([FakeResponse(200, {"Response": {"TargetText": "Hold the line!"}})])
        cfg = config(
            api_provider="tencent",
            tencent_secret_id="AKIDtest",
            tencent_secret_key="secret-key",
            api_qps=20,
        )
        translator = TencentTranslator(cfg, session=session)
        with self.assertRaises(TranslationError) as ctx:
            translator.translate("Hold the line!")
        self.assertIn("目标语言校验", str(ctx.exception))
        self.assertEqual(len(session.calls), 1)

    def test_language_mapping(self):
        session = FakeSession([FakeResponse(200, {"Response": {"TargetText": "你好"}})])
        cfg = config(
            api_provider="tencent",
            tencent_secret_id="AKIDtest",
            tencent_secret_key="secret-key",
            source_language="ja",
            target_language="zh-TW",
            api_qps=20,
        )
        TencentTranslator(cfg, session=session).translate("こんにちは")
        body = json.loads(session.calls[0][2]["data"].decode("utf-8"))
        self.assertEqual(body["Source"], "ja")
        self.assertEqual(body["Target"], "zh-TW")


class BaiduTranslatorTests(unittest.TestCase):
    def test_request_form_and_md5_signature(self):
        session = FakeSession(
            [
                FakeResponse(
                    200,
                    {"from": "en", "to": "zh", "trans_result": [{"src": "Hold the line!", "dst": "守住阵线！"}]},
                )
            ]
        )
        cfg = config(
            channel_mode="api",
            api_provider="baidu",
            baidu_app_id="2024app",
            baidu_api_key="secret",
            api_qps=20,
        )
        translator = BaiduTranslator(cfg, session=session)
        self.assertEqual(translator.translate("Hold the line!"), "守住阵线！")
        method, url, kwargs = session.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://fanyi-api.baidu.com/api/trans/vip/translate")
        form = kwargs["data"]
        self.assertEqual(form["q"], "Hold the line!")
        self.assertEqual(form["from"], "en")
        self.assertEqual(form["to"], "zh")
        self.assertEqual(form["appid"], "2024app")
        expected = hashlib.md5(
            ("2024app" + "Hold the line!" + form["salt"] + "secret").encode("utf-8")
        ).hexdigest()
        self.assertEqual(form["sign"], expected)

    def test_error_code_maps_to_hint(self):
        session = FakeSession([FakeResponse(200, {"error_code": "54003", "error_msg": "Invalid Access Limit"})])
        cfg = config(api_provider="baidu", baidu_app_id="app", baidu_api_key="secret", api_qps=20)
        translator = BaiduTranslator(cfg, session=session)
        with self.assertRaises(TranslationError) as ctx:
            translator.translate("Hello")
        self.assertIn("54003", str(ctx.exception))
        self.assertIn("QPS", str(ctx.exception))

    def test_missing_credentials_hint(self):
        env_blank = {
            "BAIDU_TRANSLATE_APP_ID": "",
            "BAIDU_APP_ID": "",
            "BAIDU_TRANSLATE_KEY": "",
            "BAIDU_TRANSLATE_SECRET_KEY": "",
        }
        with mock.patch.dict(os.environ, env_blank, clear=False):
            translator = BaiduTranslator(config(api_provider="baidu"), session=FakeSession([]))
            with self.assertRaises(TranslationError) as ctx:
                translator.translate("Hello")
        self.assertIn("AppID", str(ctx.exception))

    def test_language_mapping(self):
        session = FakeSession([FakeResponse(200, {"trans_result": [{"dst": "你好"}]})])
        cfg = config(
            api_provider="baidu",
            baidu_app_id="app",
            baidu_api_key="secret",
            source_language="ja",
            target_language="zh-TW",
            api_qps=20,
        )
        BaiduTranslator(cfg, session=session).translate("こんにちは")
        form = session.calls[0][2]["data"]
        self.assertEqual(form["from"], "jp")
        self.assertEqual(form["to"], "cht")

    def test_multi_line_result_joined(self):
        session = FakeSession(
            [
                FakeResponse(
                    200,
                    {
                        "trans_result": [
                            {"src": "Line one", "dst": "第一行"},
                            {"src": "Line two", "dst": "第二行"},
                        ]
                    },
                )
            ]
        )
        cfg = config(api_provider="baidu", baidu_app_id="app", baidu_api_key="secret", api_qps=20)
        translator = BaiduTranslator(cfg, session=session)
        self.assertEqual(translator.translate("Line one\nLine two"), "第一行\n第二行")


class _RecordingTranslator:
    def __init__(self, name: str, *, result: str | None = None, error: str | None = None) -> None:
        self.name = name
        self.result = result if result is not None else f"{name} 译文"
        self.error = error
        self.calls: list[str] = []
        self.warmups = 0

    def translate(self, text: str) -> str:
        self.calls.append(text)
        if self.error:
            raise TranslationError(self.error)
        return self.result

    def warmup(self) -> None:
        self.warmups += 1

    def list_models(self) -> list[str]:
        return []


class HybridTranslatorTests(unittest.TestCase):
    def _hybrid(self, short_route: str, *, threshold: int = 10, ai=None, api=None):
        cfg = config(
            channel_mode="hybrid",
            hybrid_short_route=short_route,
            hybrid_threshold=threshold,
        )
        ai = ai or _RecordingTranslator("ai")
        api = api or _RecordingTranslator("api")
        return HybridTranslator(cfg, ai_translator=ai, api_translator=api), ai, api

    def test_short_route_api_then_long_route_ai(self):
        hybrid, ai, api = self._hybrid("api", threshold=10)
        self.assertEqual(hybrid.translate("Start"), "api 译文")
        self.assertEqual(api.calls, ["Start"])
        self.assertEqual(ai.calls, [])
        long_text = "This is a much longer dialogue line."
        self.assertEqual(hybrid.translate(long_text), "ai 译文")
        self.assertEqual(ai.calls, [long_text])

    def test_short_route_ai_then_long_route_api(self):
        hybrid, ai, api = self._hybrid("ai", threshold=10)
        self.assertEqual(hybrid.translate("Start"), "ai 译文")
        self.assertEqual(ai.calls, ["Start"])
        long_text = "This is a much longer dialogue line."
        self.assertEqual(hybrid.translate(long_text), "api 译文")
        self.assertEqual(api.calls, [long_text])

    def test_primary_failure_falls_back_to_secondary(self):
        ai = _RecordingTranslator("ai", error="AI 失败")
        api = _RecordingTranslator("api", result="API 译文")
        hybrid, _, _ = self._hybrid("ai", threshold=10, ai=ai, api=api)
        self.assertEqual(hybrid.translate("Start"), "API 译文")
        self.assertEqual(api.calls, ["Start"])

    def test_both_channels_fail_reports_both(self):
        ai = _RecordingTranslator("ai", error="AI 失败")
        api = _RecordingTranslator("api", error="API 失败")
        hybrid, _, _ = self._hybrid("ai", threshold=10, ai=ai, api=api)
        with self.assertRaises(TranslationError) as ctx:
            hybrid.translate("Start")
        self.assertIn("AI 失败", str(ctx.exception))
        self.assertIn("API 失败", str(ctx.exception))

    def test_warmup_only_warms_ai(self):
        hybrid, ai, api = self._hybrid("api")
        hybrid.warmup()
        self.assertEqual(ai.warmups, 1)
        self.assertEqual(api.warmups, 0)


class ChannelFactoryTests(unittest.TestCase):
    def test_create_translator_by_channel(self):
        self.assertIsInstance(create_translator(config(channel_mode="ai")), OllamaTranslator)
        self.assertIsInstance(
            create_translator(config(channel_mode="api", api_provider="tencent")),
            TencentTranslator,
        )
        self.assertIsInstance(
            create_translator(config(channel_mode="api", api_provider="baidu")),
            BaiduTranslator,
        )
        self.assertIsInstance(create_translator(config(channel_mode="hybrid")), HybridTranslator)

    def test_cache_prefix_isolated_by_channel_and_provider(self):
        ai_prefix = TranslationService(config(channel_mode="ai")).cache_prefix
        tencent_prefix = TranslationService(
            config(channel_mode="api", api_provider="tencent")
        ).cache_prefix
        baidu_prefix = TranslationService(
            config(channel_mode="api", api_provider="baidu")
        ).cache_prefix
        hybrid_prefix = TranslationService(config(channel_mode="hybrid")).cache_prefix
        self.assertEqual(len({ai_prefix, tencent_prefix, baidu_prefix, hybrid_prefix}), 4)
        self.assertIn("api|", tencent_prefix)
        self.assertIn("hybrid|", hybrid_prefix)


class TermCacheTests(unittest.TestCase):
    def test_term_like_filter(self):
        self.assertTrue(_is_term_like("Nobunaga"))
        self.assertTrue(_is_term_like("Start Game"))
        self.assertTrue(_is_term_like("Good morning!"))
        self.assertTrue(_is_term_like("How are you doing today?"))
        self.assertTrue(_is_term_like("Hold the line! Reinforcements are on the way."))
        self.assertFalse(_is_term_like("Score 1200"))
        self.assertFalse(_is_term_like("Frame 12"))
        self.assertFalse(_is_term_like("word " * 13))
        self.assertFalse(_is_term_like("A" * 81))

    def test_put_async_persists_in_background(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "term_cache.json"
            cache = TermCache(path=path)
            cache.put_async("en|zh-CN", "Good morning!", "早上好！")
            self.assertTrue(cache.flush(2.0))
            self.assertEqual(cache.get("en|zh-CN", "good morning"), "早上好！")
            reloaded = TermCache(path=path)
            self.assertEqual(reloaded.get("en|zh-CN", "Good morning!"), "早上好！")
            cache.close()

    def test_put_get_persist_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "term_cache.json"
            cache = TermCache(path=path, max_size=50)
            self.assertEqual(len(cache), 0)
            cache.put("en|zh-CN", "Nobunaga", "信长")
            self.assertEqual(cache.get("en|zh-CN", "nobunaga!"), "信长")
            self.assertIsNone(cache.get("ja|zh-CN", "Nobunaga"))
            reloaded = TermCache(path=path, max_size=50)
            self.assertEqual(reloaded.get("en|zh-CN", "NOBUNAGA"), "信长")
            reloaded.clear()
            self.assertEqual(len(reloaded), 0)
            self.assertIsNone(TermCache(path=path).get("en|zh-CN", "Nobunaga"))

    def test_lru_max_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = TermCache(path=Path(tmp) / "c.json", max_size=20)
            for i in range(25):
                cache.put("en|zh-CN", f"Name{i}", f"名字{i}")
            self.assertEqual(len(cache), 20)
            self.assertIsNone(cache.get("en|zh-CN", "Name0"))
            self.assertEqual(cache.get("en|zh-CN", "Name24"), "名字24")

    def test_match_terms_respects_word_boundaries_and_stopwords(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = TermCache(path=Path(tmp) / "c.json")
            cache.put("en|zh-CN", "Al", "阿尔")
            cache.put("en|zh-CN", "Alice", "爱丽丝")
            cache.put("en|zh-CN", "Nobunaga", "信长")
            cache.put("en|zh-CN", "Start", "开始游戏")
            matches = cache.match_terms("en|zh-CN", "Start Alice meets Nobunaga near a palace.")
            self.assertEqual(matches, [("Nobunaga", "信长"), ("Alice", "爱丽丝")])

    def test_match_terms_supports_multiword_names_and_rejects_phrases(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = TermCache(path=Path(tmp) / "c.json")
            cache.put("en|zh-CN", "Nobunaga Oda", "织田信长")
            cache.put("en|zh-CN", "Good morning", "早上好")
            cache.put("en|zh-CN", "Hold the line", "守住")
            matches = cache.match_terms("en|zh-CN", "Nobunaga Oda met his allies.")
            self.assertEqual(matches, [("Nobunaga Oda", "织田信长")])

    def test_pinned_entries_survive_lru_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            cache = TermCache(path=path, max_size=20)
            cache.put("en|zh-CN", "Important", "重要译文")
            self.assertTrue(cache.set_pinned("en|zh-CN", "important", True))
            self.assertFalse(cache.set_pinned("en|zh-CN", "missing", True))
            for i in range(25):
                cache.put("en|zh-CN", f"Name{i}", f"名字{i}")
            # 锁定条目不占未锁定上限，也不会被 LRU 淘汰
            self.assertEqual(cache.get("en|zh-CN", "Important"), "重要译文")
            self.assertEqual(cache.pinned_count(), 1)
            self.assertEqual(len(cache.entries()), 21)
            self.assertIsNone(cache.get("en|zh-CN", "Name0"))
            self.assertEqual(cache.get("en|zh-CN", "Name24"), "名字24")

            reloaded = TermCache(path=path, max_size=20)
            self.assertEqual(reloaded.get("en|zh-CN", "Important"), "重要译文")
            pinned_entries = [e for e in reloaded.entries() if e["pinned"]]
            self.assertEqual(len(pinned_entries), 1)
            self.assertEqual(pinned_entries[0]["source"], "Important")

            # 清空缓存默认保留锁定条目
            reloaded.clear()
            self.assertEqual(reloaded.get("en|zh-CN", "Important"), "重要译文")
            self.assertEqual(len(reloaded), 1)
            # 显式 keep_pinned=False 才全部清空
            reloaded.clear(keep_pinned=False)
            self.assertEqual(len(reloaded), 0)

    def test_set_max_size_evicts_only_unpinned(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            cache = TermCache(path=path, max_size=50)
            cache.put("en|zh-CN", "Keep", "保留")
            cache.set_pinned("en|zh-CN", "Keep", True)
            for i in range(30):
                cache.put("en|zh-CN", f"Item{i}", f"条目{i}")
            cache.set_max_size(20)
            self.assertEqual(cache.get("en|zh-CN", "Keep"), "保留")
            self.assertEqual(len(cache.entries()), 21)
            self.assertIsNone(cache.get("en|zh-CN", "Item9"))
            self.assertEqual(cache.get("en|zh-CN", "Item10"), "条目10")
            self.assertEqual(cache.get("en|zh-CN", "Item29"), "条目29")

    def test_pinned_entry_not_overwritten_by_background_and_put_keeps_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = TermCache(path=Path(tmp) / "c.json")
            cache.put("en|zh-CN", "Nobunaga", "信长")
            cache.set_pinned("en|zh-CN", "Nobunaga", True)
            # 后台异步翻译不应覆盖用户锁定的条目
            cache.put_async("en|zh-CN", "Nobunaga", "错误译文")
            self.assertTrue(cache.flush(2.0))
            self.assertEqual(cache.get("en|zh-CN", "Nobunaga"), "信长")
            # 手动编辑译文时保留锁定状态
            cache.put("en|zh-CN", "Nobunaga", "织田信长")
            self.assertEqual(cache.get("en|zh-CN", "Nobunaga"), "织田信长")
            self.assertEqual(cache.pinned_count(), 1)
            cache.close()

    def test_legacy_prefix_detection_and_prune(self):
        current = "en|zh-CN|ai|ollama|http://127.0.0.1:11434|qwen2.5:1.5b|tencent"
        self.assertTrue(is_legacy_term_prefix("en|zh-CN"))
        self.assertFalse(is_legacy_term_prefix(current))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            cache = TermCache(path=path)
            cache.put("en|zh-CN", "Rance", "兰斯")
            cache.put("en|zh-CN", "Pinned", "锁定")
            cache.set_pinned("en|zh-CN", "Pinned", True)
            cache.put(current, "Rance", "兰斯")
            self.assertEqual(cache.legacy_count(), 2)
            # 默认只清理未锁定的旧格式条目，锁定条目保留
            removed = cache.prune_legacy()
            self.assertEqual(removed, 1)
            self.assertIsNone(cache.get("en|zh-CN", "Rance"))
            self.assertEqual(cache.get("en|zh-CN", "Pinned"), "锁定")
            self.assertEqual(cache.get(current, "Rance"), "兰斯")
            self.assertEqual(cache.legacy_count(), 1)
            # 显式 keep_pinned=False 才把锁定旧条目也清掉
            self.assertEqual(cache.prune_legacy(keep_pinned=False), 1)
            self.assertEqual(cache.legacy_count(), 0)
            self.assertEqual(len(cache), 1)
            reloaded = TermCache(path=path)
            self.assertIsNone(reloaded.get("en|zh-CN", "Rance"))
            self.assertEqual(reloaded.get(current, "Rance"), "兰斯")

    def test_reload_if_changed_applies_external_edit(self):
        current = "en|zh-CN|ai|ollama|http://127.0.0.1:11434|qwen2.5:1.5b|tencent"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            cache = TermCache(path=path)
            cache.put(current, "Rance", "雷卡诺")
            self.assertFalse(cache.reload_if_changed())
            # 模拟用户手动编辑 term_cache.json
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw[current]["rance"]["translation"] = "兰斯"
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            st = path.stat()
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
            self.assertTrue(cache.reload_if_changed())
            self.assertEqual(cache.get(current, "Rance"), "兰斯")
            self.assertFalse(cache.reload_if_changed())

    def test_entries_and_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            cache = TermCache(path=path)
            cache.put("en|zh-CN|ai|ollama|u|m|tencent", "Nobunaga", "信长")
            cache.put("en|zh-CN|ai|ollama|u|m|tencent", "Good morning!", "早上好！")
            entries = cache.entries()
            self.assertEqual(len(entries), 2)
            self.assertEqual(
                {(e["source"], e["translation"]) for e in entries},
                {("Nobunaga", "信长"), ("Good morning!", "早上好！")},
            )
            self.assertTrue(cache.remove("en|zh-CN|ai|ollama|u|m|tencent", "nobunaga"))
            self.assertFalse(cache.remove("en|zh-CN|ai|ollama|u|m|tencent", "missing"))
            self.assertEqual(len(cache.entries()), 1)
            reloaded = TermCache(path=path)
            self.assertIsNone(reloaded.get("en|zh-CN|ai|ollama|u|m|tencent", "Nobunaga"))
            self.assertEqual(
                reloaded.get("en|zh-CN|ai|ollama|u|m|tencent", "Good morning!"), "早上好！"
            )


class ServiceTermCacheTests(unittest.TestCase):
    def test_term_cache_hit_skips_translator_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "term_cache.json"
            term_cache = TermCache(path=path)
            session = FakeSession([FakeResponse(200, {"message": {"content": "信长"}})])
            translator = OllamaTranslator(config(), session=session)
            service = TranslationService(config(), cache=TranslationCache(), term_cache=term_cache)
            service.translator = translator
            service._attach_glossary()
            first, cached_first, _ = service.translate("Nobunaga")
            self.assertEqual(first, "信长")
            self.assertFalse(cached_first)
            self.assertEqual(len(session.calls), 1)
            # 译文先返回，后台线程异步写入缓存；等待后台落盘后再验证
            self.assertTrue(term_cache.flush(2.0))
            self.assertEqual(term_cache.get(service.term_prefix, "Nobunaga"), "信长")

            # 新缓存对象（模拟重启，同一模型/通道）：直接命中缓存，不调用翻译器
            reloaded = TermCache(path=path)
            restarted = TranslationService(config(), cache=TranslationCache(), term_cache=reloaded)
            fake = _RecordingTranslator("restarted", result="不应该调用")
            restarted.translator = fake
            restarted._attach_glossary()
            second, cached_second, _ = restarted.translate("NOBUNAGA")
            self.assertEqual(second, "信长")
            self.assertTrue(cached_second)
            self.assertEqual(fake.calls, [])
            term_cache.close()
            reloaded.close()

    def test_term_cache_isolated_between_models_and_channels(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "term_cache.json"
            term_cache = TermCache(path=path)
            service = TranslationService(
                config(model="qwen2.5:1.5b"), cache=TranslationCache(), term_cache=term_cache
            )
            service.translator = _RecordingTranslator("weak", result="错误译文")
            service._attach_glossary()
            service.translate("Nobunaga")
            self.assertTrue(term_cache.flush(2.0))

            # 切换到更强的模型：不能复用弱模型缓存的错误译文，应重新翻译
            stronger = TranslationService(
                config(model="qwen2.5:3b"), cache=TranslationCache(), term_cache=term_cache
            )
            fake = _RecordingTranslator("strong", result="信长")
            stronger.translator = fake
            stronger._attach_glossary()
            result, cached, _ = stronger.translate("Nobunaga")
            self.assertEqual(result, "信长")
            self.assertFalse(cached)
            self.assertEqual(fake.calls, ["Nobunaga"])

            # 切换到机器翻译 API 通道同样隔离
            api_service = TranslationService(
                config(channel_mode="api", api_provider="tencent"),
                cache=TranslationCache(),
                term_cache=term_cache,
            )
            fake_api = _RecordingTranslator("api", result="信长API")
            api_service.translator = fake_api
            api_service._attach_glossary()
            api_result, api_cached, _ = api_service.translate("Nobunaga")
            self.assertEqual(api_result, "信长API")
            self.assertFalse(api_cached)
            self.assertEqual(fake_api.calls, ["Nobunaga"])
            term_cache.close()

    def test_common_phrase_cached_in_background_and_hit_next_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "term_cache.json"
            term_cache = TermCache(path=path)
            fake = _RecordingTranslator("first", result="早上好！")
            service = TranslationService(
                config(), cache=TranslationCache(), term_cache=term_cache
            )
            service.translator = fake
            service._attach_glossary()
            # 第一次：译文立即返回，后台线程异步写缓存
            first, cached_first, _ = service.translate("Good morning!")
            self.assertEqual(first, "早上好！")
            self.assertFalse(cached_first)
            self.assertEqual(fake.calls, ["Good morning!"])
            self.assertTrue(term_cache.flush(2.0))
            self.assertEqual(term_cache.get(service.term_prefix, "good morning!"), "早上好！")

            # 第二次（模拟重启后同句再次出现）：直接命中常用句缓存，不再调用翻译器
            reloaded = TermCache(path=path)
            service2 = TranslationService(
                config(),
                cache=TranslationCache(),
                term_cache=reloaded,
            )
            fake2 = _RecordingTranslator("second", result="不应该调用")
            service2.translator = fake2
            service2._attach_glossary()
            second, cached_second, _ = service2.translate("Good morning!")
            self.assertEqual(second, "早上好！")
            self.assertTrue(cached_second)
            self.assertEqual(fake2.calls, [])
            term_cache.close()
            reloaded.close()

    def test_long_sentence_requires_repeated_occurrence_to_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            term_cache = TermCache(path=Path(tmp) / "term_cache.json")
            service = TranslationService(
                config(), cache=TranslationCache(), term_cache=term_cache
            )
            fake = _RecordingTranslator("x", result="这是一句只出现一次的长台词。")
            service.translator = fake
            service._attach_glossary()
            text = "This long one-off dialogue line should not be cached immediately."
            first, cached_first, _ = service.translate(text)
            self.assertEqual(first, "这是一句只出现一次的长台词。")
            self.assertFalse(cached_first)
            self.assertTrue(term_cache.flush(2.0))
            # 只出现一次的长句不写入持久化缓存
            self.assertIsNone(term_cache.get(service.term_prefix, text))
            self.assertEqual(len(term_cache), 0)

            # 第二次出现（命中内存缓存）后才晋升到持久化缓存
            second, cached_second, _ = service.translate(text)
            self.assertEqual(second, "这是一句只出现一次的长台词。")
            self.assertTrue(cached_second)
            self.assertTrue(term_cache.flush(2.0))
            self.assertEqual(term_cache.get(service.term_prefix, text), "这是一句只出现一次的长台词。")
            self.assertEqual(fake.calls, [text])
            term_cache.close()

    def test_short_term_and_greeting_cached_on_first_occurrence(self):
        with tempfile.TemporaryDirectory() as tmp:
            term_cache = TermCache(path=Path(tmp) / "term_cache.json")
            service = TranslationService(
                config(), cache=TranslationCache(), term_cache=term_cache
            )
            service.translator = _RecordingTranslator("x", result="早上好！")
            service._attach_glossary()
            service.translate("Good morning!")
            service.translate("Nobunaga")
            self.assertTrue(term_cache.flush(2.0))
            self.assertEqual(term_cache.get(service.term_prefix, "Good morning!"), "早上好！")
            self.assertEqual(term_cache.get(service.term_prefix, "Nobunaga"), "早上好！")
            term_cache.close()

    def test_dynamic_and_long_text_not_written_to_term_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            term_cache = TermCache(path=Path(tmp) / "term_cache.json")
            fake = _RecordingTranslator("x", result="译文")
            service = TranslationService(
                config(), cache=TranslationCache(), term_cache=term_cache
            )
            service.translator = fake
            service._attach_glossary()
            service.translate("Frame 42")
            service.translate(" ".join(["word"] * 13))
            self.assertTrue(term_cache.flush(2.0))
            self.assertIsNone(term_cache.get(service.term_prefix, "Frame 42"))
            self.assertIsNone(term_cache.get(service.term_prefix, " ".join(["word"] * 13)))
            self.assertEqual(len(term_cache), 0)
            term_cache.close()

    def test_edited_cache_translation_used_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            term_cache = TermCache(path=Path(tmp) / "term_cache.json")
            service = TranslationService(
                config(), cache=TranslationCache(), term_cache=term_cache
            )
            service.translator = _RecordingTranslator("first", result="旧译文")
            service._attach_glossary()
            service.translate("Nobunaga")
            self.assertTrue(term_cache.flush(2.0))

            service.translator = _RecordingTranslator("second", result="不应该调用")
            cached_text, cached, _ = service.translate("Nobunaga")
            self.assertEqual(cached_text, "旧译文")
            self.assertTrue(cached)

            # 模拟在缓存编辑窗口里改成正确译文：保存后清空内存 LRU，立即生效
            term_cache.put(service.term_prefix, "Nobunaga", "信长")
            service.cache.clear()
            edited, cached_again, _ = service.translate("Nobunaga")
            self.assertEqual(edited, "信长")
            self.assertTrue(cached_again)
            self.assertEqual(service.translator.calls, [])
            term_cache.close()

    def test_loading_legacy_global_prefix_does_not_shadow_current_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "term_cache.json"
            term_cache = TermCache(path=path)
            service = TranslationService(
                config(), cache=TranslationCache(), term_cache=term_cache
            )
            self.assertNotEqual(service.term_prefix, "en|zh-CN")
            # 旧版全局前缀里用户改成了“兰斯”，当前模型/通道范围里仍是旧的“雷卡诺”
            term_cache.put("en|zh-CN", "Rance", "兰斯")
            term_cache.put(service.term_prefix, "Rance", "雷卡诺")
            fake = _RecordingTranslator("x", result="不应该调用")
            service.translator = fake
            service._attach_glossary()
            result, cached, _ = service.translate("Rance")
            # 只读当前生效范围的缓存（旧全局前缀不生效）
            self.assertEqual(result, "雷卡诺")
            self.assertTrue(cached)
            self.assertEqual(fake.calls, [])

            # 在当前生效范围里修改后，清空内存 LRU 立即生效
            term_cache.flush(2.0)
            term_cache.put(service.term_prefix, "Rance", "兰斯")
            service.cache.clear()
            result2, cached2, _ = service.translate("Rance")
            self.assertEqual(result2, "兰斯")
            self.assertTrue(cached2)
            self.assertEqual(fake.calls, [])

            # 清理旧格式缓存后，当前范围的修改不受影响
            self.assertEqual(term_cache.prune_legacy(), 1)
            self.assertEqual(term_cache.get(service.term_prefix, "Rance"), "兰斯")
            term_cache.close()

    def test_glossary_hint_injected_for_long_sentence_with_cached_term(self):
        with tempfile.TemporaryDirectory() as tmp:
            term_cache = TermCache(path=Path(tmp) / "term_cache.json")
            session = FakeSession(
                [FakeResponse(200, {"message": {"content": "信长带着大军来了！"}})]
            )
            translator = OllamaTranslator(config(), session=session)
            service = TranslationService(config(), cache=TranslationCache(), term_cache=term_cache)
            service.translator = translator
            service._attach_glossary()
            term_cache.put(service.term_prefix, "Nobunaga", "信长")
            result, cached, _ = service.translate("Nobunaga is coming with a huge army!")
            self.assertEqual(result, "信长带着大军来了！")
            self.assertFalse(cached)
            system_prompt = session.calls[0][2]["json"]["messages"][0]["content"]
            self.assertIn("Nobunaga → 信长", system_prompt)
            self.assertIsNone(
                term_cache.get(service.term_prefix, "Nobunaga is coming with a huge army!")
            )
            term_cache.close()

    def test_glossary_hint_injected_for_short_sentence_with_cached_term(self):
        with tempfile.TemporaryDirectory() as tmp:
            term_cache = TermCache(path=Path(tmp) / "term_cache.json")
            session = FakeSession([FakeResponse(200, {"message": {"content": "你好，兰斯。"}})])
            translator = OllamaTranslator(config(), session=session)
            service = TranslationService(config(), cache=TranslationCache(), term_cache=term_cache)
            service.translator = translator
            service._attach_glossary()
            term_cache.put(service.term_prefix, "Rance", "兰斯")
            # 短句 "Hello, Rance" 同样会注入术语参考（不限于长句）
            self.assertEqual(
                term_cache.match_terms(service.term_prefix, "Hello, Rance"),
                [("Rance", "兰斯")],
            )
            result, cached, _ = service.translate("Hello, Rance")
            self.assertEqual(result, "你好，兰斯。")
            self.assertFalse(cached)
            system_prompt = session.calls[0][2]["json"]["messages"][0]["content"]
            self.assertIn("Rance → 兰斯", system_prompt)
            # 短句（≤4 词且 ≤32 字符）首次出现后仍会整句写入常用句缓存（后台异步）
            self.assertTrue(term_cache.flush(2.0))
            self.assertEqual(term_cache.get(service.term_prefix, "Hello, Rance"), "你好，兰斯。")
            term_cache.close()

    def test_term_cache_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            term_cache = TermCache(path=Path(tmp) / "term_cache.json")
            service = TranslationService(
                config(term_cache_enabled=False),
                cache=TranslationCache(),
                term_cache=term_cache,
            )
            term_cache.put(service.term_prefix, "Nobunaga", "信长")
            fake = _RecordingTranslator("x", result="新的译文")
            service.translator = fake
            result, cached, _ = service.translate("Nobunaga")
            self.assertEqual(result, "新的译文")
            self.assertFalse(cached)
            self.assertEqual(fake.calls, ["Nobunaga"])


class ContextTranslationTests(unittest.TestCase):
    def test_context_off_sends_only_current_line(self):
        session = FakeSession(
            [
                FakeResponse(200, {"message": {"content": "你好"}}),
                FakeResponse(200, {"message": {"content": "世界"}}),
            ]
        )
        translator = OllamaTranslator(config(context_enabled=False), session=session)
        translator.translate("Hello")
        translator.translate("World")
        for call in session.calls:
            messages = call[2]["json"]["messages"]
            self.assertEqual(len(messages), 2)
            self.assertEqual(messages[0]["role"], "system")
            self.assertEqual(messages[1]["role"], "user")
            self.assertNotIn("最近几句对话", messages[0]["content"])

    def test_context_on_includes_history_in_ollama(self):
        session = FakeSession(
            [
                FakeResponse(200, {"message": {"content": "你好"}}),
                FakeResponse(200, {"message": {"content": "我很好"}}),
            ]
        )
        translator = OllamaTranslator(
            config(context_enabled=True, context_turns=3), session=session
        )
        translator.translate("Hello")
        translator.translate("How are you?")
        messages = session.calls[1][2]["json"]["messages"]
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "user"])
        self.assertEqual(messages[1]["content"], "Hello")
        self.assertEqual(messages[2]["content"], "你好")
        self.assertEqual(messages[3]["content"], "How are you?")
        self.assertIn("最近几句对话", messages[0]["content"])

    def test_context_turns_limit(self):
        session = FakeSession(
            [FakeResponse(200, {"message": {"content": f"译文{i}"}}) for i in range(5)]
        )
        translator = OllamaTranslator(
            config(context_enabled=True, context_turns=2), session=session
        )
        for text in ["One", "Two", "Three", "Four", "Five"]:
            translator.translate(text)
        messages = session.calls[-1][2]["json"]["messages"]
        self.assertEqual(
            [m["role"] for m in messages],
            ["system", "user", "assistant", "user", "assistant", "user"],
        )
        self.assertEqual(
            [m["content"] for m in messages[1:5]],
            ["Three", "译文2", "Four", "译文3"],
        )

    def test_context_on_includes_history_in_openai_compat(self):
        session = FakeSession(
            [
                FakeResponse(200, {"choices": [{"message": {"content": "你好"}}]}),
                FakeResponse(200, {"choices": [{"message": {"content": "再见"}}]}),
            ]
        )
        translator = OpenAICompatTranslator(
            config(
                engine="deepseek",
                model="deepseek-flash",
                openai_api_key="k",
                context_enabled=True,
            ),
            session=session,
        )
        translator.translate("Hello")
        translator.translate("Goodbye")
        messages = session.calls[1][2]["json"]["messages"]
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "user"])
        self.assertEqual(messages[1]["content"], "Hello")
        self.assertEqual(messages[2]["content"], "你好")

    def test_context_on_includes_history_in_claude(self):
        session = FakeSession(
            [
                FakeResponse(200, {"content": [{"type": "text", "text": "你好"}]}),
                FakeResponse(200, {"content": [{"type": "text", "text": "再见"}]}),
            ]
        )
        translator = ClaudeTranslator(
            config(
                engine="claude",
                model="claude-haiku-4-5",
                openai_api_key="k",
                context_enabled=True,
            ),
            session=session,
        )
        translator.translate("Hello")
        translator.translate("Goodbye")
        payload = session.calls[1][2]["json"]
        self.assertIn("最近几句对话", payload["system"])
        self.assertEqual([m["role"] for m in payload["messages"]], ["user", "assistant", "user"])
        self.assertEqual(payload["messages"][1]["content"], "你好")

    def test_term_cache_hit_updates_context_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            term_cache = TermCache(path=Path(tmp) / "term_cache.json")
            session = FakeSession([FakeResponse(200, {"message": {"content": "他来了"}})])
            translator = OllamaTranslator(config(context_enabled=True), session=session)
            service = TranslationService(
                config(context_enabled=True),
                cache=TranslationCache(),
                term_cache=term_cache,
            )
            service.translator = translator
            service._attach_glossary()
            term_cache.put(service.term_prefix, "Nobunaga", "信长")
            result, cached, _ = service.translate("Nobunaga")
            self.assertEqual(result, "信长")
            self.assertTrue(cached)
            service.translate("He is coming")
            messages = session.calls[0][2]["json"]["messages"]
            term_cache.close()
        self.assertEqual(messages[1]["content"], "Nobunaga")
        self.assertEqual(messages[2]["content"], "信长")


class CacheAndServiceTests(unittest.TestCase):
    def test_cache_hit_skips_second_request(self):
        session = FakeSession([FakeResponse(200, {"message": {"content": "守住！"}})])
        translator = OllamaTranslator(config(), session=session)
        service = TranslationService(config(term_cache_enabled=False), cache=TranslationCache())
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
