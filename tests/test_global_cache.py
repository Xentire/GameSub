from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gamesub.config import AppConfig
from gamesub.global_cache import GlobalCache, language_scope
from gamesub.pipeline import PipelineWorker
from gamesub.translator import (
    OllamaTranslator,
    TermCache,
    TranslationCache,
    TranslationService,
)


def config(**overrides):
    cfg = AppConfig()
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


class _RecordingTranslator:
    def __init__(self, result: str) -> None:
        self.result = result
        self.calls: list[str] = []

    def translate(self, text: str) -> str:
        self.calls.append(text)
        return self.result

    def warmup(self) -> None:
        return None

    def list_models(self) -> list[str]:
        return []


class _FakeResponse:
    def __init__(self, payload) -> None:
        self.status_code = 200
        self._payload = payload
        self.text = str(payload)

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return _FakeResponse({"message": {"content": self.content}})


def _bump_mtime_ns(path: Path) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))


class GlobalCacheStoreTests(unittest.TestCase):
    def test_get_normalizes_and_reloads_external_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "global_cache.json"
            cache = GlobalCache(path=path)
            self.assertIsNone(cache.get("en|zh-CN", "Rance"))
            self.assertEqual(cache.save_scope("en|zh-CN", [("Rance", "兰斯")]), 1)
            self.assertEqual(cache.get("en|zh-CN", "  rance "), "兰斯")
            self.assertEqual(GlobalCache(path=path).get("en|zh-CN", "Rance"), "兰斯")

            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["en|zh-CN"]["rance"]["translation"] = "蕾丝"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            _bump_mtime_ns(path)

            self.assertTrue(cache.reload_if_changed())
            self.assertEqual(cache.get("en|zh-CN", "Rance"), "蕾丝")
            self.assertFalse(cache.reload_if_changed())

    def test_save_scope_replaces_only_target_language_bucket(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "global_cache.json"
            cache = GlobalCache(path=path)
            cache.save_scope("en|zh-CN", [("Rance", "兰斯"), ("Nobunaga", "信长")])
            cache.save_scope("ja|zh-CN", [("ランス", "兰斯")])

            cache.save_scope("en|zh-CN", [("Rance", "蕾丝")])
            reloaded = GlobalCache(path=path)
            self.assertEqual(reloaded.get("en|zh-CN", "Rance"), "蕾丝")
            self.assertIsNone(reloaded.get("en|zh-CN", "Nobunaga"))
            self.assertEqual(reloaded.get("ja|zh-CN", "ランス"), "兰斯")


class GlobalCacheServiceTests(unittest.TestCase):
    def _make_service(self, tmp: str, *, global_pairs, local_pairs=()):
        global_cache = GlobalCache(path=Path(tmp) / "global_cache.json")
        if global_pairs:
            global_cache.save_scope(language_scope("en", "zh-CN"), list(global_pairs))
        term_cache = TermCache(path=Path(tmp) / "term_cache.json")
        service = TranslationService(
            config(),
            cache=TranslationCache(),
            term_cache=term_cache,
            global_cache=global_cache,
        )
        for source, translation in local_pairs:
            term_cache.put(service.term_prefix, source, translation)
        fake = _RecordingTranslator("不应该调用")
        service.translator = fake
        service._attach_glossary()
        return service, term_cache, global_cache, fake

    def test_global_takes_priority_over_local_and_stays_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, term_cache, global_cache, fake = self._make_service(
                tmp,
                global_pairs=[("Rance", "兰斯")],
                local_pairs=[("Rance", "雷卡诺")],
            )
            global_bytes = global_cache.path.read_bytes()

            result, cached, _ = service.translate("Rance")
            self.assertEqual(result, "兰斯")
            self.assertTrue(cached)
            self.assertEqual(fake.calls, [])

            # 再次命中内存整句 LRU：仍不会把全局译文/词条写回局部或全局文件
            again, cached_again, _ = service.translate("rance")
            self.assertEqual(again, "兰斯")
            self.assertTrue(cached_again)
            self.assertTrue(term_cache.flush(2.0))
            self.assertEqual(term_cache.get(service.term_prefix, "Rance"), "雷卡诺")
            self.assertEqual(global_cache.path.read_bytes(), global_bytes)
            term_cache.close()

    def test_global_hit_with_empty_local_does_not_backfill_local_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, term_cache, global_cache, fake = self._make_service(
                tmp, global_pairs=[("Rance", "兰斯")]
            )
            global_bytes = global_cache.path.read_bytes()

            for _ in range(3):
                result, cached, _ = service.translate("Rance")
                self.assertEqual(result, "兰斯")
                self.assertTrue(cached)
            service.note_cached_hit("Rance", "兰斯")
            self.assertTrue(term_cache.flush(2.0))
            self.assertIsNone(term_cache.get(service.term_prefix, "Rance"))
            self.assertEqual(len(term_cache), 0)
            self.assertEqual(fake.calls, [])
            self.assertEqual(global_cache.path.read_bytes(), global_bytes)
            term_cache.close()

    def test_global_exact_phrase_has_no_length_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            phrase = (
                "Hello, Rance! The reinforcements are on their way to the castle right now."
            )
            translated = "你好，兰斯！增援部队正赶往城堡。"
            service, term_cache, global_cache, fake = self._make_service(
                tmp, global_pairs=[(phrase, translated)]
            )
            global_bytes = global_cache.path.read_bytes()
            result, cached, _ = service.translate(phrase)
            self.assertEqual(result, translated)
            self.assertTrue(cached)
            self.assertEqual(fake.calls, [])
            self.assertTrue(term_cache.flush(2.0))
            self.assertIsNone(term_cache.get(service.term_prefix, phrase))
            self.assertEqual(global_cache.path.read_bytes(), global_bytes)
            term_cache.close()

    def test_global_terms_injected_into_ai_glossary_with_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            global_cache = GlobalCache(path=Path(tmp) / "global_cache.json")
            global_cache.save_scope(
                language_scope("en", "zh-CN"),
                [("Rance", "兰斯"), ("Nobunaga", "信长")],
            )
            term_cache = TermCache(path=Path(tmp) / "term_cache.json")
            session = _FakeSession("你好，兰斯和信长。")
            translator = OllamaTranslator(config(), session=session)
            service = TranslationService(
                config(),
                cache=TranslationCache(),
                term_cache=term_cache,
                global_cache=global_cache,
            )
            service.translator = translator
            service._attach_glossary()
            # 当前档案里同名词条是旧错译，术语参考应以全局为准
            term_cache.put(service.term_prefix, "Rance", "雷卡诺")

            glossary = service._glossary_for("Hello, Rance and Nobunaga")
            self.assertIn(("Rance", "兰斯"), glossary)
            self.assertIn(("Nobunaga", "信长"), glossary)
            self.assertNotIn(("Rance", "雷卡诺"), glossary)

            result, cached, _ = service.translate("Hello, Rance and Nobunaga")
            self.assertEqual(result, "你好，兰斯和信长。")
            self.assertFalse(cached)
            system_prompt = session.calls[0][2]["json"]["messages"][0]["content"]
            self.assertIn("Rance → 兰斯", system_prompt)
            self.assertNotIn("Rance → 雷卡诺", system_prompt)
            self.assertIn("Nobunaga → 信长", system_prompt)
            term_cache.close()

    def test_pipeline_worker_passes_global_cache(self):
        global_cache = GlobalCache(path=Path(tempfile.gettempdir()) / "gamesub-missing-global.json")
        worker = PipelineWorker(config(), cache=TranslationCache(), global_cache=global_cache)
        self.assertIs(worker._global_cache, global_cache)


if __name__ == "__main__":
    unittest.main()
