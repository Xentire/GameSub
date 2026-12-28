from __future__ import annotations

import logging
import threading
import time

import cv2
import numpy as np
from PySide6.QtCore import QThread, Signal

from . import windows
from .capture import create_capture
from .config import AppConfig
from .ocr import OcrService
from .subtitle import extract_text_blocks, normalize_text, ocr_boxes, similarity
from .translator import TranslationCache, TranslationError, TranslationService

_logger = logging.getLogger("gamesub.pipeline")


class PipelineWorker(QThread):
    """后台流水线：抓帧 → 全屏 OCR → 场景变化检测 → 独立翻译线程 → 只发布当前场景结果。

    扫描与翻译分离在两个线程中：
    - 扫描线程持续抓帧 + OCR：文本一变化/消失就立刻让旧场景失效并清空覆盖层；
    - 翻译线程只处理最新场景：结果返回时若场景代数已变化则直接丢弃，
      避免“原文已经消失，译文才刚出现”以及旧译文盖住新字幕；
    - 缓存命中的文本（菜单、HUD 等）直接同步发布，不必等模型。
    """

    # payload: {
    #   "items": [{"original", "translated", "source": (x1,y1,x2,y2) 比例, "kind"}],
    #   "obstacles": [(x1,y1,x2,y2) 比例, ...],
    #   "ocr_ms": float, "trans_ms": float, "cached": bool,
    #   "seq": int, "partial": bool,
    # }
    subtitle_ready = Signal(object)
    subtitle_cleared = Signal()
    status_changed = Signal(str)
    error_occurred = Signal(str)

    def __init__(
        self,
        config: AppConfig,
        cache: TranslationCache | None = None,
        term_cache=None,
        global_cache=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self._cache = cache or TranslationCache()
        self._term_cache = term_cache
        self._global_cache = global_cache
        self._stop_event = threading.Event()
        self._capture = None
        self._ocr: OcrService | None = None
        self._service: TranslationService | None = None
        self._last_error = ""
        self._failed_until: dict[str, float] = {}

        # 场景代数：每次场景变化/失效都会递增；翻译结果只有代数仍匹配才发布
        self._state_lock = threading.Lock()
        self._scene_gen = 0
        self._scene_active = False

        # 场景稳定确认：新文本需要连续两次（可模糊匹配）OCR 结果一致才切换，
        # 避免花体/动态文字每次识别结果不同导致覆盖层反复清空、重绘而闪屏。
        self._scene_signature: tuple[str, ...] = ()
        self._scene_blocks: list = []
        self._has_scene = False
        self._empty_since = 0.0
        self._pending_signature: tuple[str, ...] = ()
        self._pending_blocks: list = []
        self._pending_items: list = []
        self._pending_reads = 0
        self._scene_confirm_reads = 2

        # 最新翻译任务槽：只保留最后一个，快速换字幕时自动丢弃排队中的旧任务
        self._job_cond = threading.Condition()
        self._pending_job: dict | None = None
        self._trans_thread: threading.Thread | None = None

    def stop(self) -> None:
        self._stop_event.set()
        with self._job_cond:
            self._job_cond.notify_all()

    # ------------------------------------------------------------------ 翻译线程
    def _translation_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._job_cond:
                while self._pending_job is None and not self._stop_event.is_set():
                    self._job_cond.wait(0.25)
                if self._stop_event.is_set():
                    return
                job = self._pending_job
                self._pending_job = None
            self._run_job(job)

    def _is_scene_current(self, gen: int) -> bool:
        with self._state_lock:
            return self._scene_active and gen == self._scene_gen

    def _run_job(self, job: dict) -> None:
        gen = int(job["gen"])
        entries: list[dict] = job["entries"]
        if not self._is_scene_current(gen):
            return
        started = time.perf_counter()
        all_cached = True
        last_exc: Exception | None = None
        for entry in entries:
            if entry.get("translated") is not None:
                continue
            if self._stop_event.is_set() or not self._is_scene_current(gen):
                return  # 画面已经变化，放弃过期任务
            key = entry["key"]
            if self._failed_until.get(key, 0.0) > time.perf_counter():
                continue
            try:
                translated, cached, _single_ms = self._service.translate(entry["text"])
            except TranslationError as exc:
                last_exc = exc
                self._failed_until[key] = time.perf_counter() + 15.0
                _logger.warning("文本块翻译失败，已跳过：%r（%s）", entry["text"], exc)
                continue
            self._failed_until.pop(key, None)
            if not cached:
                all_cached = False
            entry["translated"] = translated

        items = [
            {
                "original": entry["text"],
                "translated": entry["translated"],
                "source": entry["source"],
                "kind": entry["kind"],
            }
            for entry in entries
            if entry.get("translated")
        ]
        trans_ms = (time.perf_counter() - started) * 1000.0
        if not items:
            if last_exc is not None:
                self.error_occurred.emit(str(last_exc))
            return
        with self._state_lock:
            if not self._scene_active or gen != self._scene_gen:
                return  # 翻译期间文本已消失/变化，丢弃过期译文
            self.subtitle_ready.emit(
                {
                    "items": items,
                    "obstacles": job["obstacles"],
                    "ocr_ms": job["ocr_ms"],
                    "trans_ms": trans_ms,
                    "cached": all_cached,
                    "seq": gen,
                    "partial": False,
                }
            )

    # ------------------------------------------------------------------ 场景辅助
    def _invalidate_scene(self, *, emit_clear: bool) -> None:
        """让当前场景失效（丢弃在途翻译结果），可选立即清空覆盖层。"""
        with self._state_lock:
            self._scene_gen += 1
            self._scene_active = False
            if emit_clear:
                self.subtitle_cleared.emit()

    def _scene_is_active(self) -> bool:
        with self._state_lock:
            return bool(self._scene_active)

    def _reset_pending(self) -> None:
        self._pending_signature = ()
        self._pending_blocks = []
        self._pending_items = []
        self._pending_reads = 0

    def _reset_scene_state(self) -> None:
        self._reset_pending()
        self._scene_signature = ()
        self._scene_blocks = []
        self._has_scene = False
        self._empty_since = 0.0

    def _blocks_match(self, left, right) -> bool:
        """两组文本块是否可视为同一场景（容忍 OCR 少量字符抖动）。"""
        if not left or not right:
            return False
        if len(left) != len(right):
            return False
        threshold = max(0.75, min(0.99, float(self.config.similarity or 0.86)))
        for a, b in zip(left, right):
            na = normalize_text(getattr(a, "text", a))
            nb = normalize_text(getattr(b, "text", b))
            if not na and not nb:
                continue
            if na == nb:
                continue
            if similarity(na, nb) < threshold:
                return False
        return True

    def _observe_blocks(
        self,
        blocks,
        ocr_items,
        *,
        frame_w: int,
        frame_h: int,
        top: int,
        ocr_ms: float,
    ) -> None:
        """处理一次非空 OCR 结果：确认新场景，或忽略瞬时/轻微抖动。"""
        self._empty_since = 0.0
        signature = tuple(normalize_text(block.text) for block in blocks)

        # 与当前场景一致：不重新翻译；若之前因 OCR 漏帧已失效，则用缓存恢复显示
        if self._has_scene and (signature == self._scene_signature or self._blocks_match(self._scene_blocks, blocks)):
            self._reset_pending()
            if not self._scene_is_active():
                self._scene_signature = signature
                self._has_scene = self._activate_scene(
                    blocks, ocr_items, frame_w=frame_w, frame_h=frame_h, top=top, ocr_ms=ocr_ms
                )
            return

        # 新场景需要连续两次（模糊）一致的识别结果才切换，避免 OCR 噪声导致闪屏
        if self._pending_blocks and self._blocks_match(self._pending_blocks, blocks):
            self._pending_reads += 1
            self._pending_blocks = list(blocks)
            self._pending_items = list(ocr_items or [])
            self._pending_signature = signature
        else:
            self._pending_blocks = list(blocks)
            self._pending_items = list(ocr_items or [])
            self._pending_signature = signature
            self._pending_reads = 1

        if self._pending_reads < max(1, int(self._scene_confirm_reads)):
            return

        pending_blocks = self._pending_blocks
        pending_items = self._pending_items
        pending_signature = self._pending_signature
        self._reset_pending()
        self._scene_signature = pending_signature
        self._scene_blocks = list(pending_blocks)
        self._has_scene = self._activate_scene(
            pending_blocks, pending_items, frame_w=frame_w, frame_h=frame_h, top=top, ocr_ms=ocr_ms
        )
        self._last_error = ""

    def _handle_empty_blocks(self, now: float, clear_after_s: float) -> None:
        """OCR 没有识别到文本：宽限期后清空覆盖层，期间保留旧场景等待文本恢复。"""
        self._reset_pending()
        if not self._has_scene:
            return
        if self._empty_since <= 0.0:
            self._empty_since = now
            # 先让在途翻译失效，防止刚算完的旧译文又冒出来
            self._invalidate_scene(emit_clear=False)
            return
        if (now - self._empty_since) >= clear_after_s:
            self._reset_scene_state()
            self._invalidate_scene(emit_clear=True)

    def _activate_scene(
        self,
        blocks,
        ocr_items,
        *,
        frame_w: int,
        frame_h: int,
        top: int,
        ocr_ms: float,
    ) -> bool:
        """新场景出现：缓存命中先立即显示；未命中的交给翻译线程；旧场景立即失效。"""
        prefix = self._service.cache_prefix
        now = time.perf_counter()

        def to_ratio(box: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
            x1, y1, x2, y2 = box
            return (x1 / frame_w, (top + y1) / frame_h, x2 / frame_w, (top + y2) / frame_h)

        entries: list[dict] = []
        for block in blocks:
            key = normalize_text(block.text)
            cached = self._cache.get(prefix, block.text)
            if cached is not None:
                # 整句缓存命中也会累计出现次数：重复出现的长句才晋升到持久化缓存
                self._service.note_cached_hit(block.text, cached)
            entries.append(
                {
                    "key": key,
                    "text": block.text,
                    "source": to_ratio(block.bbox),
                    "kind": block.kind,
                    "translated": cached,
                }
            )
        obstacles = [to_ratio(box) for box in ocr_boxes(ocr_items)]
        cached_items = [
            {
                "original": entry["text"],
                "translated": entry["translated"],
                "source": entry["source"],
                "kind": entry["kind"],
            }
            for entry in entries
            if entry["translated"]
        ]
        pending = [
            entry
            for entry in entries
            if not entry["translated"] and self._failed_until.get(entry["key"], 0.0) <= now
        ]

        with self._state_lock:
            self._scene_gen += 1
            gen = self._scene_gen
            self._scene_active = True

        if cached_items:
            # 缓存命中的文本（菜单、HUD 等）先显示，不必等模型；旧场景中已消失的块随之移除
            self.subtitle_ready.emit(
                {
                    "items": cached_items,
                    "obstacles": obstacles,
                    "ocr_ms": ocr_ms,
                    "trans_ms": 0.0,
                    "cached": True,
                    "seq": gen,
                    "partial": bool(pending),
                }
            )
        else:
            # 新场景还没有可显示的译文：先清掉旧译文，避免旧译文盖住新出现的英文字幕
            self.subtitle_cleared.emit()

        if pending:
            job = {
                "gen": gen,
                "entries": entries,
                "obstacles": obstacles,
                "ocr_ms": ocr_ms,
            }
            with self._job_cond:
                self._pending_job = job
                self._job_cond.notify()
            return True
        return bool(cached_items)

    # ------------------------------------------------------------------ 线程主体
    def run(self) -> None:  # noqa: C901 - 流水线逻辑集中在此，保持可读
        cfg = self.config
        self.status_changed.emit("正在初始化 OCR…")
        try:
            self._ocr = OcrService(min_score=cfg.ocr_min_score, threads=cfg.ocr_threads)
            self._ocr.ensure_loaded()
        except Exception as exc:  # noqa: BLE001
            _logger.exception("OCR 初始化失败")
            self.error_occurred.emit(f"OCR 初始化失败：{exc}")
            return

        self.status_changed.emit("正在初始化翻译器…")
        try:
            self._service = TranslationService(
                cfg,
                cache=self._cache,
                term_cache=self._term_cache,
                global_cache=self._global_cache,
            )
            self._service.warmup()
        except Exception as exc:  # noqa: BLE001
            _logger.exception("翻译器初始化失败")
            self.error_occurred.emit(f"翻译器初始化失败：{exc}")
            return

        try:
            # 每 interval_ms 才抓一次帧做 OCR；WGC 按刷新率逐帧回调并复制整屏会持续占用约 1 个 CPU 核
            min_update_interval = max(16, int(cfg.interval_ms // 2))
            self._capture = create_capture(
                cfg.window_hwnd,
                cfg.window_title,
                min_update_interval_ms=min_update_interval,
            )
            self._capture.start()
        except Exception as exc:  # noqa: BLE001
            _logger.exception("窗口捕获初始化失败")
            self.error_occurred.emit(f"窗口捕获初始化失败：{exc}")
            return

        self._trans_thread = threading.Thread(
            target=self._translation_loop, name="gamesub-translate", daemon=True
        )
        self._trans_thread.start()

        self.status_changed.emit("运行中 · 按 F8 开关")
        interval = cfg.interval_ms / 1000.0
        last_ocr = 0.0
        prev_small = None
        self._was_foreground = False
        self._last_error = ""
        self._reset_scene_state()

        try:
            while not self._stop_event.is_set():
                loop_started = time.perf_counter()
                if not windows.is_window(cfg.window_hwnd):
                    if self._has_scene:
                        self._invalidate_scene(emit_clear=True)
                    self._reset_scene_state()
                    self.error_occurred.emit("目标窗口已关闭，字幕已停止")
                    break
                if windows.is_minimized(cfg.window_hwnd) or not windows.is_foreground(cfg.window_hwnd):
                    if self._has_scene or self._was_foreground:
                        had_scene = self._has_scene
                        self._invalidate_scene(emit_clear=had_scene)
                        self._reset_scene_state()
                        prev_small = None
                    self._was_foreground = False
                    time.sleep(0.1)
                    continue
                self._was_foreground = True

                # 文本消失后的宽限计时：到点立刻清空，不再让旧译文长时间停留
                if self._empty_since > 0.0 and self._has_scene:
                    self._handle_empty_blocks(time.perf_counter(), cfg.clear_after_s)

                frame = self._capture.grab()
                if frame is None or getattr(frame, "size", 0) == 0:
                    time.sleep(0.03)
                    continue

                frame_h, frame_w = frame.shape[:2]
                if frame_w <= 0 or frame_h <= 0:
                    time.sleep(0.03)
                    continue
                if cfg.scan_mode == "full":
                    top = 0
                    region = frame
                else:
                    top = max(0, int(frame_h * (1.0 - cfg.band_ratio)))
                    region = frame[top:, :]
                if region.size == 0:
                    time.sleep(0.03)
                    continue

                now = time.perf_counter()
                small = cv2.resize(region, (160, 48), interpolation=cv2.INTER_AREA)
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                changed = prev_small is None or float(np.mean(cv2.absdiff(gray, prev_small))) >= 1.5
                prev_small = gray
                if not changed and (now - last_ocr) < max(1.0, interval * 3):
                    time.sleep(0.03)
                    continue

                try:
                    items, ocr_ms = self._ocr.recognize(region)
                except Exception as exc:  # noqa: BLE001
                    _logger.exception("OCR 识别失败")
                    self.error_occurred.emit(f"OCR 识别失败：{exc}")
                    time.sleep(0.5)
                    continue
                last_ocr = time.perf_counter()

                blocks = extract_text_blocks(
                    items,
                    min_score=cfg.ocr_min_score,
                    source_language=cfg.source_language,
                    target_language=cfg.target_language,
                    frame_size=(frame_w, frame_h),
                )

                if blocks:
                    # 新场景需连续两次一致识别才切换；同一场景的轻微 OCR 抖动不重复翻译
                    self._observe_blocks(
                        blocks,
                        items,
                        frame_w=frame_w,
                        frame_h=frame_h,
                        top=top,
                        ocr_ms=ocr_ms,
                    )
                else:
                    self._handle_empty_blocks(time.perf_counter(), cfg.clear_after_s)

                elapsed = time.perf_counter() - loop_started
                sleep_for = interval - elapsed
                if sleep_for > 0:
                    time.sleep(sleep_for)
        finally:
            self._stop_event.set()
            with self._job_cond:
                self._job_cond.notify_all()
            if self._trans_thread is not None:
                self._trans_thread.join(timeout=2.0)
            self._invalidate_scene(emit_clear=False)
            if self._capture is not None:
                try:
                    self._capture.close()
                except Exception:  # noqa: BLE001
                    _logger.exception("关闭窗口捕获失败")
            self.status_changed.emit("已停止")
