from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from gamesub.config import AppConfig  # noqa: E402
from gamesub.overlay import SubtitleOverlayManager  # noqa: E402
from gamesub.pipeline import PipelineWorker  # noqa: E402
from gamesub.translator import TranslationCache  # noqa: E402


@dataclass
class _FakeBlock:
    text: str
    bbox: tuple[float, float, float, float]
    kind: str = "subtitle"


class _FakeService:
    cache_prefix = "fake|prefix"

    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = mapping
        self.cached_hits: list[tuple[str, str]] = []

    def translate(self, text: str) -> tuple[str, bool, float]:
        return self.mapping[text], False, 1.0

    def note_cached_hit(self, text: str, translation: str) -> None:
        self.cached_hits.append((text, translation))


class ConfigMigrationTests(unittest.TestCase):
    def test_old_clear_after_default_is_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"clear_after_s": 2.2}), encoding="utf-8")
            cfg = AppConfig.load(path)
        self.assertAlmostEqual(cfg.clear_after_s, 0.25)

    def test_custom_clear_after_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"clear_after_s": 1.0}), encoding="utf-8")
            cfg = AppConfig.load(path)
        self.assertAlmostEqual(cfg.clear_after_s, 1.0)


class PipelineStaleResultTests(unittest.TestCase):
    def setUp(self):
        self.worker = PipelineWorker(AppConfig(), cache=TranslationCache())
        self.worker._service = _FakeService({"Hello": "你好", "World": "世界"})
        self.ready: list[dict] = []
        self.cleared: list[int] = []
        self.worker.subtitle_ready.connect(self.ready.append)
        self.worker.subtitle_cleared.connect(lambda: self.cleared.append(1))

    def _job(self, gen: int, text: str = "Hello") -> dict:
        return {
            "gen": gen,
            "entries": [
                {
                    "key": text.casefold(),
                    "text": text,
                    "source": (0.1, 0.8, 0.5, 0.9),
                    "kind": "subtitle",
                    "translated": None,
                }
            ],
            "obstacles": [],
            "ocr_ms": 10.0,
        }

    def test_stale_translation_is_discarded(self):
        self.worker._scene_gen = 5
        self.worker._scene_active = True
        self.worker._run_job(self._job(4))
        self.assertEqual(self.ready, [])

    def test_current_translation_is_emitted(self):
        self.worker._scene_gen = 5
        self.worker._scene_active = True
        self.worker._run_job(self._job(5))
        self.assertEqual(len(self.ready), 1)
        self.assertEqual(self.ready[0]["items"][0]["translated"], "你好")
        self.assertEqual(self.ready[0]["seq"], 5)

    def test_cached_blocks_emit_immediately_and_new_scene_clears_old(self):
        # 有缓存命中：立即发出部分结果，不必等模型
        self.worker._cache.put("fake|prefix", "Hello", "你好")
        self.ready.clear()
        self.cleared.clear()
        blocks = [
            _FakeBlock("Hello", (100, 700, 400, 740)),
            _FakeBlock("World", (500, 700, 800, 740)),
        ]
        active = self.worker._activate_scene(
            blocks, [], frame_w=1600, frame_h=900, top=0, ocr_ms=12.0
        )
        self.assertTrue(active)
        self.assertEqual(len(self.ready), 1)
        self.assertEqual(self.ready[0]["items"][0]["translated"], "你好")
        self.assertTrue(self.ready[0]["partial"])
        self.assertEqual(self.worker._service.cached_hits, [("Hello", "你好")])
        self.assertIsNotNone(self.worker._pending_job)

        # 新场景完全没有缓存：先清空旧译文，避免旧译文盖住新字幕
        self.worker._pending_job = None
        self.ready.clear()
        self.cleared.clear()
        fresh_blocks = [_FakeBlock("Unknown", (100, 100, 300, 140))]
        self.worker._activate_scene(
            fresh_blocks, [], frame_w=1600, frame_h=900, top=0, ocr_ms=12.0
        )
        self.assertEqual(len(self.cleared), 1)
        self.assertEqual(self.ready, [])

    def _observe(self, blocks):
        self.worker._observe_blocks(blocks, [], frame_w=1600, frame_h=900, top=0, ocr_ms=8.0)

    def test_new_scene_needs_two_consistent_reads_before_activating(self):
        block = _FakeBlock("Hello", (100, 700, 400, 740))
        self._observe([block])
        self.assertEqual(self.worker._pending_reads, 1)
        self.assertEqual(self.worker._scene_blocks, [])
        self.assertEqual(self.ready, [])
        self.assertEqual(self.cleared, [])

        self._observe([block])
        self.assertEqual(self.worker._pending_reads, 0)
        self.assertEqual([b.text for b in self.worker._scene_blocks], ["Hello"])
        self.assertEqual(len(self.cleared), 1)
        self.assertIsNotNone(self.worker._pending_job)

    def test_transient_noise_does_not_clear_current_scene(self):
        self.worker._cache.put("fake|prefix", "Hello", "你好")
        block = _FakeBlock("Hello", (100, 700, 400, 740))
        self._observe([block])
        self._observe([block])
        self.ready.clear()
        self.cleared.clear()
        gen_before = self.worker._scene_gen

        self._observe([_FakeBlock("GGANANAGA", (100, 100, 300, 140))])
        self._observe([block])
        self.assertEqual(self.cleared, [])
        self.assertEqual(self.ready, [])
        self.assertEqual(self.worker._scene_gen, gen_before)
        self.assertEqual([b.text for b in self.worker._scene_blocks], ["Hello"])

    def test_same_scene_after_brief_empty_frame_restores_from_cache_without_clear(self):
        self.worker._cache.put("fake|prefix", "Hello", "你好")
        block = _FakeBlock("Hello", (100, 700, 400, 740))
        self._observe([block])
        self._observe([block])
        self.ready.clear()
        self.cleared.clear()

        self.worker._handle_empty_blocks(10.0, 0.4)
        self.assertFalse(self.worker._scene_is_active())
        self.assertEqual(self.cleared, [])

        self._observe([block])
        self.assertTrue(self.worker._scene_is_active())
        self.assertEqual(self.cleared, [])
        self.assertEqual(len(self.ready), 1)
        self.assertEqual(self.ready[0]["items"][0]["translated"], "你好")

    def test_empty_grace_clears_after_timeout(self):
        self.worker._cache.put("fake|prefix", "Hello", "你好")
        block = _FakeBlock("Hello", (100, 700, 400, 740))
        self._observe([block])
        self._observe([block])
        self.cleared.clear()

        self.worker._handle_empty_blocks(10.0, 0.4)
        self.assertEqual(self.cleared, [])
        self.worker._handle_empty_blocks(10.5, 0.4)
        self.assertEqual(len(self.cleared), 1)
        self.assertFalse(self.worker._has_scene)
        self.assertEqual(self.worker._scene_blocks, [])

    def test_blocks_match_tolerates_minor_ocr_text_jitter(self):
        left = [_FakeBlock("The thick fog was crowded with blurry figures.", (0, 0, 1, 1))]
        right = [_FakeBlock("The thick fog was crowded with blurry figure.", (0, 0, 1, 1))]
        self.assertTrue(self.worker._blocks_match(left, right))
        self.assertFalse(self.worker._blocks_match(left, [_FakeBlock("Completely new line.", (0, 0, 1, 1))]))


class OverlayRelayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_duplicate_scene_does_not_relayout(self):
        manager = SubtitleOverlayManager()
        target = QRect(100, 100, 1280, 720)
        items = [
            {
                "original": "Start",
                "translated": "开始游戏",
                "source": (0.45, 0.4, 0.55, 0.45),
                "kind": "menu",
            }
        ]
        obstacles = [items[0]["source"]]
        calls: list[int] = []
        original = manager._relayout

        def counted() -> None:
            calls.append(1)
            original()

        manager._relayout = counted  # type: ignore[method-assign]
        try:
            manager.set_scene(target, items, obstacles)
            manager.set_scene(target, items, obstacles)
            self.assertEqual(len(calls), 1)
        finally:
            manager.close()

    def test_update_scene_without_changes_skips_overlay_relayout(self):
        manager = SubtitleOverlayManager()
        target = QRect(100, 100, 1280, 720)
        items = [
            {
                "original": "Start",
                "translated": "开始游戏",
                "source": (0.45, 0.4, 0.55, 0.45),
                "kind": "menu",
            }
        ]
        try:
            manager.set_scene(target, items, [items[0]["source"]])
            overlay = manager.active_items()[0][1]
            calls: list[int] = []
            original = overlay._relayout

            def counted() -> None:
                calls.append(1)
                original()

            overlay._relayout = counted  # type: ignore[method-assign]
            # 相同场景再次更新不应触发重排/刷新
            manager.set_scene(target, items, [items[0]["source"]])
            overlay.update_scene(
                overlay._target,
                overlay._source_rect,
                overlay._obstacles,
                text="开始游戏",
                original="Start",
                prefer_side=True,
            )
            self.assertEqual(calls, [])
        finally:
            manager.close()

    def test_obstacle_jitter_keeps_overlay_position_when_still_valid(self):
        manager = SubtitleOverlayManager()
        target = QRect(100, 100, 1280, 720)
        source = (0.4, 0.8, 0.6, 0.86)
        items = [
            {
                "original": "Start",
                "translated": "开始游戏",
                "source": source,
                "kind": "menu",
            }
        ]
        try:
            manager.set_scene(target, items, [source])
            overlay = manager.active_items()[0][1]
            geometry_before = overlay.geometry()
            self.assertTrue(overlay.isVisible())
            calls: list[int] = []
            original = overlay._relayout

            def counted() -> None:
                calls.append(1)
                original()

            overlay._relayout = counted  # type: ignore[method-assign]
            new_obstacles = list(overlay._obstacles) + [QRect(104, 104, 8, 8)]
            overlay.update_scene(
                overlay._target,
                overlay._source_rect,
                new_obstacles,
                text=overlay.current_text(),
                original=overlay._original,
                prefer_side=True,
            )
            self.assertEqual(calls, [])
            self.assertEqual(overlay.geometry(), geometry_before)
        finally:
            manager.close()

    def test_clear_keeps_overlay_mapped_transparent_without_show_hide(self):
        manager = SubtitleOverlayManager()
        target = QRect(100, 100, 1280, 720)
        source = (0.4, 0.8, 0.6, 0.86)
        items = [
            {
                "original": "Start",
                "translated": "开始游戏",
                "source": source,
                "kind": "menu",
            }
        ]
        try:
            manager.prepare(2)
            self.assertEqual(len(manager._overlays), 2)
            self.assertTrue(all(o.isVisible() for o in manager._overlays))
            manager.set_scene(target, items, [source])
            overlay = manager.active_items()[0][1]
            self.assertEqual(manager.visible_count(), 1)
            calls = {"show": 0, "hide": 0}
            orig_show = overlay.show
            orig_hide = overlay.hide

            def counted_show() -> None:
                calls["show"] += 1
                orig_show()

            def counted_hide() -> None:
                calls["hide"] += 1
                orig_hide()

            overlay.show = counted_show  # type: ignore[method-assign]
            overlay.hide = counted_hide  # type: ignore[method-assign]
            manager.clear()
            # 无字幕时窗口保持映射（重绘成全透明），不再 hide()
            self.assertTrue(overlay.isVisible())
            self.assertEqual(overlay.current_text(), "")
            self.assertEqual(manager.visible_count(), 0)
            manager.set_scene(target, items, [source])
            self.assertEqual(overlay.current_text(), "开始游戏")
            self.assertEqual(manager.visible_count(), 1)
            self.assertEqual(calls, {"show": 0, "hide": 0})
        finally:
            manager.close()

    def test_overlay_disables_system_background_erase(self):
        manager = SubtitleOverlayManager()
        try:
            manager.prepare(1)
            overlay = manager._overlays[0]
            self.assertTrue(overlay.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground))
        finally:
            manager.close()

    def test_repeated_clear_does_not_repaint_empty_overlays(self):
        manager = SubtitleOverlayManager()
        target = QRect(100, 100, 1280, 720)
        source = (0.4, 0.8, 0.6, 0.86)
        items = [
            {
                "original": "Start",
                "translated": "开始游戏",
                "source": source,
                "kind": "menu",
            }
        ]
        try:
            manager.prepare(4)
            manager.set_scene(target, items, [source])
            overlay = manager.active_items()[0][1]
            manager.clear()
            updates = {"count": 0}
            original_update = overlay.update

            def counted_update(*args, **kwargs) -> None:
                updates["count"] += 1
                original_update(*args, **kwargs)

            overlay.update = counted_update  # type: ignore[method-assign]
            # 已经是空白的覆盖层再次 clear 时不应触发任何窗口重绘
            manager.clear()
            overlay.clear_subtitle()
            self.assertEqual(updates["count"], 0)
        finally:
            manager.close()


if __name__ == "__main__":
    unittest.main()
