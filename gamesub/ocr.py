from __future__ import annotations

import logging
import time

from .subtitle import OcrItem

_logger = logging.getLogger("gamesub.ocr")


class OcrService:
    """RapidOCR（PP-OCR ONNX）封装，仅 CPU 推理，内存占用小。"""

    def __init__(self, min_score: float = 0.5, threads: int = 4) -> None:
        self.min_score = float(min_score)
        self.threads = int(threads)
        self._engine = None

    def ensure_loaded(self) -> None:
        if self._engine is not None:
            return
        from rapidocr_onnxruntime import RapidOCR

        # 默认 limit_type=min 会把 1280x231 的字幕条短边放大到 736（宽 ~4000px），
        # 单帧要 1~2 秒；改成按最长边限制后约 100ms。
        try:
            self._engine = RapidOCR(
                det_limit_type="max",
                det_limit_side_len=960,
                intra_op_num_threads=self.threads,
                inter_op_num_threads=1,
            )
        except TypeError:
            try:
                self._engine = RapidOCR(intra_op_num_threads=self.threads)
            except TypeError:
                self._engine = RapidOCR()
        _logger.info("RapidOCR 初始化完成（threads=%s）", self.threads)

    def recognize(self, image_bgr) -> tuple[list[OcrItem], float]:
        self.ensure_loaded()
        started = time.perf_counter()
        result, _elapse = self._engine(image_bgr)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        items: list[OcrItem] = []
        if result:
            for raw in result:
                item = OcrItem.from_raw(raw)
                if item is not None and item.score >= self.min_score:
                    items.append(item)
        return items, elapsed_ms
