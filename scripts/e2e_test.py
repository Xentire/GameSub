"""GameSub 端到端自测。

流程：
1. 弹出一个合成"游戏窗口"（深色画面 + 底部英文字幕，字幕每几秒换一句）。
2. 直接阶段：分别用 Windows Graphics Capture / PrintWindow 抓帧 → 裁剪底部字幕区
   → RapidOCR → 字幕清洗 → Ollama 小模型翻译，逐句打印耗时与结果，并检查抓帧是否黑屏。
3. 流水线阶段：启动真实的 PipelineWorker（带前台判断、帧差门控、去重、缓存），
   字幕自动轮换，验证 subtitle_ready 信号、Overlay 显示与截图。

用法（在 GameSub 根目录）：
    .venv\\Scripts\\python.exe scripts\\e2e_test.py
    .venv\\Scripts\\python.exe scripts\\e2e_test.py --capture printwindow --skip-pipeline
    .venv\\Scripts\\python.exe scripts\\e2e_test.py --model qwen2.5:3b --pipeline-seconds 16
"""

from __future__ import annotations

import argparse
import ctypes
import re
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
from PySide6.QtCore import QEventLoop, QRect, QRectF, QTimer, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPen  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from gamesub import windows  # noqa: E402
from gamesub.config import AppConfig, log_dir  # noqa: E402

LINES = [
    "Hold the line! Reinforcements are on the way.",
    "The gate is sealed. Find another way around.",
    "You have not seen the last of me!",
    "Take cover! They are firing at us!",
    "Quest updated: reach the northern tower before dawn.",
]

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


# ---------------------------------------------------------------------- 合成游戏窗口
class FakeGameWindow(QWidget):
    """模拟游戏画面：深色场景 + 底部白色描边字幕。"""

    def __init__(self, width: int = 1280, height: int = 720) -> None:
        super().__init__(None)
        self.setWindowTitle("GameSub E2E 合成游戏窗口")
        self.resize(width, height)
        self._line = LINES[0]
        self._frame_no = 0

    def set_line(self, text: str) -> None:
        self._line = text
        self._frame_no += 1
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        w, h = self.width(), self.height()

        # 深色渐变背景，模拟游戏夜景
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0.0, QColor(18, 24, 38))
        grad.setColorAt(0.55, QColor(34, 42, 58))
        grad.setColorAt(1.0, QColor(10, 12, 18))
        p.fillRect(self.rect(), grad)

        # 一些简单几何图形，模拟场景与 HUD（避免整屏纯色）
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(52, 64, 84))
        p.drawRect(0, int(h * 0.62), w, int(h * 0.10))
        p.setBrush(QColor(70, 84, 108))
        for i in range(6):
            x = int(w * (0.08 + i * 0.15))
            p.drawRect(x, int(h * 0.30) - (i % 3) * 24, int(w * 0.06), int(h * 0.32) + (i % 3) * 24)
        p.setBrush(QColor(230, 190, 80))
        p.drawEllipse(int(w * 0.84), int(h * 0.10), 46, 46)

        # 模拟游戏 HUD 英文提示（位于字幕上方，用于验证中文译文不会遮住其他英文文本）
        hud_font = QFont("Segoe UI")
        hud_font.setBold(True)
        hud_font.setPixelSize(26)
        p.setFont(hud_font)
        hud_metrics = QFontMetrics(hud_font)
        hud_text = "Press E to interact"
        hud_w = hud_metrics.horizontalAdvance(hud_text)
        hud_x = (w - hud_w) // 2
        hud_baseline = int(h * 0.755)
        p.setPen(QPen(QColor(0, 0, 0, 255)))
        for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2)):
            p.drawText(hud_x + dx, hud_baseline + dy, hud_text)
        p.setPen(QPen(QColor(255, 226, 140)))
        p.drawText(hud_x, hud_baseline, hud_text)

        # 底部字幕：白字黑边
        font = QFont("Segoe UI")
        font.setBold(True)
        font.setPixelSize(34)
        p.setFont(font)
        metrics = QFontMetrics(font)
        text = self._line
        text_w = metrics.horizontalAdvance(text)
        # 太长时等比缩小，保证单行落在画面内
        max_w = int(w * 0.92)
        if text_w > max_w:
            font.setPixelSize(max(18, int(34 * max_w / text_w)))
            p.setFont(font)
            metrics = QFontMetrics(font)
            text_w = metrics.horizontalAdvance(text)
        x = (w - text_w) // 2
        baseline = h - int(h * 0.085)
        p.setPen(QPen(QColor(0, 0, 0, 255)))
        for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3), (-2, -2), (2, -2), (-2, 2), (2, 2)):
            p.drawText(x + dx, baseline + dy, text)
        p.setPen(QPen(QColor(255, 255, 255, 255)))
        p.drawText(x, baseline, text)

        # 左上角小字，模拟帧计数，方便确认画面在刷新
        p.setPen(QPen(QColor(160, 200, 255)))
        p.setFont(QFont("Consolas", 12))
        p.drawText(16, 28, f"GameSub E2E  frame={self._frame_no}")
        p.end()


# ---------------------------------------------------------------------- 工具函数
def pump(app: QApplication, seconds: float) -> None:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        app.processEvents()
        time.sleep(0.02)


def force_foreground(hwnd: int) -> bool:
    """把合成窗口切到前台（SetForegroundWindow 在后台进程里可能被系统拦截，用 ALT 键绕过）。"""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if windows.is_foreground(hwnd):
        return True
    user32.keybd_event(0x12, 0, 0, 0)
    user32.SetForegroundWindow(wintypes.HWND(hwnd))
    user32.keybd_event(0x12, 0, 2, 0)
    time.sleep(0.15)
    return windows.is_foreground(hwnd)


def normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def text_match_ratio(ocr_text: str, original: str) -> float:
    a, b = normalize_text(ocr_text), normalize_text(original)
    if not a or not b:
        return 0.0
    # 用 difflib 做字符级相似度，容忍 OCR 少量错字
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a, b).ratio()


def has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def grab_first_frame(capture, timeout: float = 3.0) -> np.ndarray | None:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        frame = capture.grab()
        if frame is not None and getattr(frame, "size", 0) > 0:
            return frame
        time.sleep(0.03)
    return None


# ---------------------------------------------------------------------- 阶段一：直接抓帧
def run_direct(app: QApplication, win: FakeGameWindow, cfg: AppConfig, backend: str) -> bool:
    from gamesub.capture import PrintWindowCapture, WGCCapture
    from gamesub.ocr import OcrService
    from gamesub.overlay import SubtitleOverlay, SubtitleOverlayManager
    from gamesub.subtitle import extract_text_blocks, ocr_boxes
    from gamesub.translator import TranslationService

    print(f"\n=== 阶段一：直接抓帧 / OCR / 翻译（backend={backend}） ===")
    hwnd = int(win.winId())
    rect = windows.get_client_rect(hwnd)
    print(f"目标窗口 hwnd={hwnd} client_rect={rect}")

    if backend == "printwindow":
        capture = PrintWindowCapture(hwnd)
    else:
        try:
            capture = WGCCapture(hwnd, win.windowTitle())
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] 创建 {backend} 捕获失败：{exc}")
            return False
    capture.start()

    ok = True
    try:
        # 1) 抓帧健康检查
        frame = grab_first_frame(capture, timeout=3.0)
        if frame is None:
            print(f"[FAIL] {backend} 3 秒内没有拿到帧（独占/最小化/捕获被系统禁用？）")
            return False
        height, width = frame.shape[:2]
        mean = float(frame.mean())
        std = float(frame.std())
        rect_ok = rect is None or (abs(width - rect[2]) <= 2 and abs(height - rect[3]) <= 2)
        print(
            f"首帧 shape={frame.shape} dtype={frame.dtype} mean={mean:.1f} std={std:.1f} "
            f"尺寸匹配客户区={'是' if rect_ok else f'否(客户区 {rect[2]}x{rect[3]})'}"
        )
        if mean < 3.0 or std < 3.0:
            print("[FAIL] 抓到的帧几乎全黑/纯色，捕获不可用")
            ok = False

        # 2) OCR + 翻译逐句测试
        ocr = OcrService(min_score=cfg.ocr_min_score, threads=cfg.ocr_threads)
        started = time.perf_counter()
        ocr.ensure_loaded()
        print(f"RapidOCR 加载耗时 {(time.perf_counter() - started) * 1000:.0f} ms")

        service = TranslationService(cfg)
        started = time.perf_counter()
        service.warmup()
        print(f"模型 {cfg.model} 预热耗时 {(time.perf_counter() - started):.2f} s")

        manager = SubtitleOverlayManager()
        manager.apply_style(
            mode=cfg.subtitle_mode,
            font_size=cfg.font_size,
            bg_opacity=cfg.bg_opacity,
            bottom_margin=cfg.bottom_margin,
            max_width_ratio=cfg.max_width_ratio,
        )

        print(f"\n{'-' * 100}")
        print(f"{'#':>2}  {'OCR 原文':<52} {'译文':<30} {'OCR':>6} {'翻译':>7} 结果")
        print(f"{'-' * 100}")

        def overlap_area(a: QRect, b: QRect) -> int:
            inter = a.intersected(b)
            if inter.width() <= 0 or inter.height() <= 0:
                return 0
            return inter.width() * inter.height()

        def frame_box_to_screen(x1: float, y1: float, x2: float, y2: float, frame_w: int, frame_h: int) -> QRectF:
            left, top0, cw, ch = rect
            return QRectF(
                left + (x1 / frame_w) * cw,
                top0 + (y1 / frame_h) * ch,
                max(1.0, ((x2 - x1) / frame_w) * cw),
                max(1.0, ((y2 - y1) / frame_h) * ch),
            )

        last_scene: dict | None = None
        for index, line in enumerate(LINES, start=1):
            win.set_line(line)
            pump(app, 0.55)  # 让窗口重绘并等 WGC 送来新帧

            frame = grab_first_frame(capture, timeout=1.5)
            if frame is None:
                print(f"{index:>2}  [FAIL] 抓帧超时")
                ok = False
                continue

            frame_h, frame_w = frame.shape[:2]
            if cfg.scan_mode == "full":
                top = 0
                region = frame
            else:
                top = max(0, int(frame_h * (1.0 - cfg.band_ratio)))
                region = frame[top:, :]

            try:
                items, ocr_ms = ocr.recognize(region)
            except Exception as exc:  # noqa: BLE001
                print(f"{index:>2}  [FAIL] OCR 异常：{exc}")
                ok = False
                continue

            blocks = extract_text_blocks(
                items,
                min_score=cfg.ocr_min_score,
                source_language=cfg.source_language,
                target_language=cfg.target_language,
                frame_size=(frame_w, frame_h),
            )
            matched = max(blocks, key=lambda b: text_match_ratio(b.text, line), default=None)
            ocr_text = matched.text if matched is not None else ""
            match = text_match_ratio(ocr_text, line) if ocr_text else 0.0
            ocr_pass = match >= 0.82

            translations: dict[str, str] = {}
            trans_ms = 0.0
            trans_error = ""
            for block in blocks:
                started = time.perf_counter()
                try:
                    translated, _cached, _ms = service.translate(block.text)
                    translations[block.text] = translated
                except Exception as exc:  # noqa: BLE001
                    trans_error = str(exc)
                trans_ms += (time.perf_counter() - started) * 1000.0
            matched_translation = translations.get(ocr_text, "") if ocr_text else ""
            trans_pass = bool(matched_translation) and has_cjk(matched_translation)
            if translations and not all(has_cjk(text) for text in translations.values()):
                trans_pass = False

            layout_pass = True
            overlay_count = 0
            if translations and rect is not None:
                payload_items = [
                    {
                        "original": block.text,
                        "translated": translations[block.text],
                        "source": (
                            block.bbox[0] / frame_w,
                            (top + block.bbox[1]) / frame_h,
                            block.bbox[2] / frame_w,
                            (top + block.bbox[3]) / frame_h,
                        ),
                        "kind": block.kind,
                    }
                    for block in blocks
                    if block.text in translations
                ]
                obstacle_ratios = [
                    (x1 / frame_w, (top + y1) / frame_h, x2 / frame_w, (top + y2) / frame_h)
                    for x1, y1, x2, y2 in ocr_boxes(items)
                ]
                manager.set_scene(QRect(*rect), payload_items, obstacle_ratios)
                pump(app, 0.15)
                active = manager.active_items()
                overlay_count = manager.visible_count()
                obstacle_rects = [
                    SubtitleOverlay._to_logical_rect(
                        frame_box_to_screen(x1, (top + y1), x2, (top + y2), frame_w, frame_h)
                    )
                    for x1, y1, x2, y2 in ocr_boxes(items)
                ]
                geos = [overlay.geometry() for _, overlay in active]
                overlap = 0
                for geo in geos:
                    for ob in obstacle_rects:
                        overlap += overlap_area(geo, ob)
                pair_overlap = 0
                for i, geo in enumerate(geos):
                    for other in geos[i + 1 :]:
                        pair_overlap += overlap_area(geo, other)
                layout_pass = (
                    len(active) == len(payload_items)
                    and overlay_count == len(active)
                    and overlap == 0
                    and pair_overlap == 0
                )
                last_scene = {
                    "items": payload_items,
                    "obstacles": obstacle_ratios,
                    "geos": [geo.getRect() for geo in geos],
                    "overlap": overlap + pair_overlap,
                }
                if not layout_pass:
                    print(
                        f"    [WARN] 覆盖层数量/重叠异常 overlays={len(active)}/{len(payload_items)} "
                        f"visible={overlay_count} overlap={overlap + pair_overlap}px²"
                    )

            passed = ocr_pass and trans_pass and layout_pass
            ok = ok and passed
            status = "PASS" if passed else "FAIL"
            if not ocr_pass:
                status += f"(OCR相似度{match:.2f})"
            if not trans_pass:
                status += "(译文无效)" if not trans_error else f"(翻译失败:{trans_error[:40]})"
            if not layout_pass:
                status += "(遮挡文字)"
            print(
                f"{index:>2}  {ocr_text[:50]:<52} {matched_translation[:28]:<30} "
                f"{ocr_ms:>5.0f}ms {trans_ms:>6.0f}ms {status}  [{len(blocks)}块/{overlay_count}框]"
            )

        # 3) Overlay 显示检查 + 截图
        active = manager.active_items()
        if active and last_scene is not None:
            print(f"\nOverlay 可见 {manager.visible_count()} 个：")
            for item, overlay in active:
                geo = overlay.geometry()
                print(
                    f"  - {item['translated']!r} geometry=({geo.x()},{geo.y()},{geo.width()}x{geo.height()}) "
                    f"text={overlay.current_text()!r}"
                )
            print(f"避让文字框={len(last_scene['obstacles'])} 个 重叠面积={last_scene['overlap']}px²")
            shot_dir = log_dir()
            shot_dir.mkdir(parents=True, exist_ok=True)
            shot_path = shot_dir / f"e2e_overlay_{backend}.png"
            pump(app, 0.2)
            pixmap = app.primaryScreen().grabWindow(0)
            pixmap.save(str(shot_path))
            print(f"全屏截图已保存：{shot_path}")
        else:
            print("\n[FAIL] Overlay 未显示")
            ok = False
        manager.close()
        pump(app, 0.1)
    finally:
        capture.close()
        # 给捕获线程一点退出时间
        pump(app, 0.15)
    return ok


# ---------------------------------------------------------------------- 阶段二：真实流水线
def run_pipeline(app: QApplication, win: FakeGameWindow, cfg: AppConfig, seconds: float) -> bool:
    from gamesub.overlay import SubtitleOverlay, SubtitleOverlayManager
    from gamesub.pipeline import PipelineWorker
    from gamesub.translator import TranslationCache

    print(f"\n=== 阶段二：PipelineWorker 端到端（{seconds:.0f}s） ===")
    cfg = AppConfig(**{**cfg.__dict__})
    cfg.window_hwnd = int(win.winId())
    cfg.window_title = win.windowTitle()

    if not force_foreground(cfg.window_hwnd):
        print("[WARN] 合成窗口未能切到前台，测试环境将放宽前台判断以便继续验证流水线")
    # 某些非交互/提权桌面会话里 SetForegroundWindow 会被系统拦截，这里只对合成测试窗口放宽前台判断
    orig_is_foreground = windows.is_foreground

    def _test_is_foreground(hwnd: int) -> bool:
        if int(hwnd) == int(cfg.window_hwnd):
            return True
        return orig_is_foreground(hwnd)

    windows.is_foreground = _test_is_foreground

    worker = PipelineWorker(cfg, cache=TranslationCache())
    ready: list[dict] = []
    errors: list[str] = []
    statuses: list[str] = []
    cleared = [0]

    manager = SubtitleOverlayManager()
    manager.apply_style(
        mode=cfg.subtitle_mode,
        font_size=cfg.font_size,
        bg_opacity=cfg.bg_opacity,
        bottom_margin=cfg.bottom_margin,
        max_width_ratio=cfg.max_width_ratio,
    )
    last_payload: list[dict | None] = [None]

    def on_ready(payload) -> None:
        if not isinstance(payload, dict):
            return
        ready.append(payload)
        last_payload[0] = payload

    worker.subtitle_ready.connect(on_ready)
    worker.subtitle_cleared.connect(lambda: cleared.__setitem__(0, cleared[0] + 1))
    worker.status_changed.connect(statuses.append)
    worker.error_occurred.connect(errors.append)

    tick = QTimer()
    tick.setInterval(100)

    def sync_overlay() -> None:
        if not windows.is_foreground(cfg.window_hwnd):
            # 测试环境里其他窗口（浏览器/终端）可能抢焦点，这里主动切回合成游戏窗口；
            # 流水线只在目标窗口处于前台时处理画面，所以必须在没有 payload 时也恢复前台
            force_foreground(cfg.window_hwnd)
        payload = last_payload[0]
        if not payload:
            return
        if windows.is_foreground(cfg.window_hwnd) and not windows.is_minimized(cfg.window_hwnd):
            rect = windows.get_client_rect(cfg.window_hwnd)
            if rect:
                manager.set_scene(
                    QRect(*rect),
                    payload.get("items") or [],
                    payload.get("obstacles") or [],
                )

    tick.timeout.connect(sync_overlay)
    tick.start()

    line_index = [0]
    win.set_line(LINES[0])
    line_timer = QTimer()
    line_timer.setInterval(2600)

    def next_line() -> None:
        line_index[0] += 1
        win.set_line(LINES[line_index[0] % len(LINES)])

    line_timer.timeout.connect(next_line)
    line_timer.start()

    loop = QEventLoop()
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    worker.start()
    loop.exec()

    # 结束前检查 Overlay 状态并截图
    sync_overlay()
    pump(app, 0.25)
    active = manager.active_items()
    overlay_visible = bool(active) and manager.visible_count() == len(active)
    overlay_count = len(active)
    overlay_text = " | ".join(overlay.current_text() for _, overlay in active)
    layout_ok = True
    obstacle_count = 0
    overlap = 0
    last = last_payload[0]
    if active and last:
        rect = windows.get_client_rect(cfg.window_hwnd)
        if rect:
            left, top, width, height = rect
            obstacle_rects = []
            for ox1, oy1, ox2, oy2 in last.get("obstacles") or []:
                ob = QRectF(
                    left + ox1 * width,
                    top + oy1 * height,
                    max(1.0, (ox2 - ox1) * width),
                    max(1.0, (oy2 - oy1) * height),
                )
                obstacle_rects.append(SubtitleOverlay._to_logical_rect(ob))
                obstacle_count += 1
            geos = [overlay.geometry() for _, overlay in active]
            for geo in geos:
                for ob_logical in obstacle_rects:
                    inter = geo.intersected(ob_logical)
                    if inter.width() > 0 and inter.height() > 0:
                        overlap += inter.width() * inter.height()
            for i, geo in enumerate(geos):
                for other in geos[i + 1 :]:
                    inter = geo.intersected(other)
                    if inter.width() > 0 and inter.height() > 0:
                        overlap += inter.width() * inter.height()
            layout_ok = overlap == 0
    shot_dir = log_dir()
    shot_dir.mkdir(parents=True, exist_ok=True)
    shot_path = log_dir() / "e2e_pipeline.png"
    if overlay_visible:
        app.primaryScreen().grabWindow(0).save(str(shot_path))

    line_timer.stop()
    tick.stop()
    worker.stop()
    if not worker.wait(5000):
        print("[WARN] PipelineWorker 未在 5 秒内退出")
    pump(app, 0.2)
    active_snapshot = [(overlay.current_text(), overlay.geometry().getRect()) for _, overlay in active]
    manager.close()
    windows.is_foreground = orig_is_foreground

    print(f"状态流转：{' → '.join(statuses) if statuses else '（无）'}")
    print(f"subtitle_ready 次数：{len(ready)}  清空次数：{cleared[0]}  错误：{errors if errors else '无'}")
    for i, payload in enumerate(ready, start=1):
        items = payload.get("items") or []
        summary = "；".join(
            f"{item.get('original')!r}→{item.get('translated')!r}" for item in items
        )
        print(
            f"  {i}. [{len(items)}块] {summary} "
            f"（OCR {float(payload.get('ocr_ms') or 0):.0f}ms · 翻译 {float(payload.get('trans_ms') or 0):.0f}ms"
            f"{' · 缓存' if payload.get('cached') else ''}）"
        )
    print(
        f"Overlay 可见={overlay_visible} 数量={overlay_count} 当前文本={overlay_text!r} "
        f"避让文字框={obstacle_count} 个 重叠面积={overlap}px²"
    )
    for text, geo in active_snapshot:
        print(f"  - geometry={geo} text={text!r}")
    print(f"截图={shot_path if overlay_visible else '无'}")

    ok = True
    if errors:
        print("[FAIL] 流水线出现错误")
        ok = False
    if len(ready) < 2:
        print("[FAIL] subtitle_ready 次数不足（至少应有 2 句）")
        ok = False
    if any(
        not has_cjk(str(item.get("translated") or ""))
        for payload in ready
        for item in (payload.get("items") or [])
    ):
        print("[FAIL] 存在不含中文的译文")
        ok = False
    if not overlay_visible or not overlay_text:
        print("[FAIL] Overlay 未显示或文本为空")
        ok = False
    if not layout_ok:
        print(f"[FAIL] 覆盖层遮挡了 OCR 文字框（重叠 {overlap}px²）")
        ok = False
    return ok


# ---------------------------------------------------------------------- 入口
def main() -> int:
    parser = argparse.ArgumentParser(description="GameSub 端到端自测")
    parser.add_argument("--capture", choices=["auto", "wgc", "printwindow"], default="auto", help="阶段一抓帧后端")
    parser.add_argument("--model", default="qwen2.5:1.5b", help="Ollama 模型名")
    parser.add_argument("--pipeline-seconds", type=float, default=14.0, help="阶段二运行秒数")
    parser.add_argument("--skip-direct", action="store_true", help="跳过阶段一")
    parser.add_argument("--skip-pipeline", action="store_true", help="跳过阶段二")
    parser.add_argument("--only-pipeline", action="store_true", help="只跑阶段二")
    args = parser.parse_args()

    windows.set_dpi_awareness()
    app = QApplication(sys.argv)
    app.setApplicationName("GameSubE2E")

    cfg = AppConfig.load()
    cfg.model = args.model
    cfg.window_hwnd = 0
    cfg.window_title = ""

    win = FakeGameWindow()
    win.show()
    win.raise_()
    win.activateWindow()
    force_foreground(int(win.winId()))
    pump(app, 0.8)

    ok = True
    try:
        if not args.skip_direct and not args.only_pipeline:
            backends = ["wgc", "printwindow"] if args.capture == "auto" else [args.capture]
            for backend in backends:
                ok = run_direct(app, win, cfg, backend) and ok
                win.raise_()
                win.activateWindow()
                force_foreground(int(win.winId()))
                pump(app, 0.3)
        if not args.skip_pipeline:
            ok = run_pipeline(app, win, cfg, args.pipeline_seconds) and ok
    finally:
        win.close()
        pump(app, 0.2)

    print(f"\n=== 总结：{'全部通过' if ok else '存在失败项'} ===")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
