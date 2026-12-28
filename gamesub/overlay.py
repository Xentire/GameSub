from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .windows import make_overlay_window

_WINDOW_FLAGS = (
    Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
    | Qt.WindowType.Tool
    | Qt.WindowType.WindowTransparentForInput
    | Qt.WindowType.WindowDoesNotAcceptFocus
)


def _overlap_area(a: QRect, b: QRect) -> int:
    inter = a.intersected(b)
    if inter.width() <= 0 or inter.height() <= 0:
        return 0
    return inter.width() * inter.height()


def _box_key(value):
    """把比例坐标按 0.001（1080p 约 1px）量化，忽略 OCR 框亚像素级抖动。"""
    if not value:
        return None
    try:
        return tuple(round(float(v), 3) for v in value)
    except (TypeError, ValueError):
        return repr(value)


def compute_overlay_geometry(
    target: QRect,
    width: int,
    height: int,
    source_rect: QRect | None,
    obstacles: list[QRect] | None = None,
    *,
    mode: str = "bilingual",
    bottom_margin: float = 0.06,
    prefer_side: bool = False,
) -> QRect:
    """计算覆盖层位置（逻辑像素）。

    - ``bilingual``：译文显示在 OCR 定位到的原文字幕附近，且不与任何 OCR 文字框
      （原字幕、其他英文文本、HUD 等 ``obstacles``）重叠。候选位置包括原文正上方、
      正下方、原文右侧/左侧（菜单项优先放在旁边），再逐步远离并允许小幅平移。
    - ``replace``：译文直接盖在原字幕位置（旧行为）。
    """
    width = max(1, min(int(width), max(1, target.width() - 8)))
    height = max(1, int(height))
    pad = 4
    max_left = target.left() + target.width() - pad - width
    max_top = target.top() + target.height() - pad - height

    if mode == "replace":
        left = target.left() + (target.width() - width) // 2
        top = target.top() + target.height() - int(target.height() * bottom_margin) - height
        top = max(target.top() + pad, top)
        left = max(target.left() + pad, min(left, max_left))
        return QRect(left, top, width, height)

    obs = [r for r in (obstacles or []) if r is not None and not r.isEmpty()]
    if source_rect is not None and not source_rect.isEmpty() and source_rect not in obs:
        obs.append(source_rect)

    gap = max(6, int(target.height() * 0.012))
    step = max(6, int(target.height() * 0.012))
    x_step = max(12, int(target.width() * 0.02))
    has_source = source_rect is not None and not source_rect.isEmpty()

    if prefer_side:
        region_side_r, region_side_l, region_above, region_below = 0, 1, 2, 3
    else:
        region_above, region_below, region_side_r, region_side_l = 0, 1, 2, 3

    def _x_candidates(center_x: float) -> list[tuple[int, int]]:
        base_left = round(center_x - width / 2)
        max_shift = max(0, (target.width() - width) // 2 - pad)
        raw: list[tuple[int, int]] = [(base_left, 0)]
        shift = x_step
        while shift <= max_shift:
            raw.append((base_left + shift, shift // x_step))
            raw.append((base_left - shift, shift // x_step))
            shift += x_step
        out: list[tuple[int, int]] = []
        seen: set[int] = set()
        for left, steps in raw:
            left = max(target.left() + pad, min(left, max_left))
            if left not in seen:
                seen.add(left)
                out.append((left, steps))
        return out

    def _y_candidates(center_y: float) -> list[tuple[int, int]]:
        base_top = round(center_y - height / 2)
        max_shift = max(0, (target.height() - height) // 2 - pad)
        raw: list[tuple[int, int]] = [(base_top, 0)]
        shift = step
        while shift <= max_shift:
            raw.append((base_top + shift, shift // step))
            raw.append((base_top - shift, shift // step))
            shift += step
        out: list[tuple[int, int]] = []
        seen: set[int] = set()
        for top, steps in raw:
            top = max(target.top() + pad, min(top, max_top))
            if top not in seen:
                seen.add(top)
                out.append((top, steps))
        return out

    # 候选：(rect, 距离步数, 区域优先级)
    candidates: list[tuple[QRect, int, int]] = []
    if has_source:
        x_cands = _x_candidates(source_rect.center().x())
        y_cands = _y_candidates(source_rect.center().y())

        above_base = int(source_rect.top()) - gap - height
        k = 0
        while above_base - k * step >= target.top() + pad and k <= 80:
            top = above_base - k * step
            for left, xsteps in x_cands:
                candidates.append((QRect(left, top, width, height), k + xsteps, region_above))
            k += 1

        below_base = int(source_rect.bottom()) + gap
        k = 0
        while below_base + k * step + height <= target.top() + target.height() - pad and k <= 80:
            top = below_base + k * step
            for left, xsteps in x_cands:
                candidates.append((QRect(left, top, width, height), k + xsteps, region_below))
            k += 1

        right_left = int(source_rect.right()) + gap
        k = 0
        while right_left + k * x_step + width <= target.left() + target.width() - pad and k <= 80:
            left = right_left + k * x_step
            for top, ysteps in y_cands:
                candidates.append((QRect(left, top, width, height), k + ysteps, region_side_r))
            k += 1

        left_left = int(source_rect.left()) - gap - width
        k = 0
        while left_left - k * x_step >= target.left() + pad and k <= 80:
            left = left_left - k * x_step
            for top, ysteps in y_cands:
                candidates.append((QRect(left, top, width, height), k + ysteps, region_side_l))
            k += 1

    if not candidates:
        # 还没拿到原文字幕位置时的兜底：按 bottom_margin 再上移约一个字幕行高
        fallback_bottom = (
            target.top()
            + target.height()
            - int(target.height() * bottom_margin)
            - int(target.height() * 0.055)
        )
        fallback_top = max(target.top() + pad, min(max_top, fallback_bottom - height))
        for left, xsteps in _x_candidates(target.center().x()):
            candidates.append((QRect(left, fallback_top, width, height), xsteps, 4))
        k = 1
        while fallback_top - k * step >= target.top() + pad and k <= 80:
            top = fallback_top - k * step
            for left, xsteps in _x_candidates(target.center().x()):
                candidates.append((QRect(left, top, width, height), k + xsteps, 4))
            k += 1

    best_rect: QRect | None = None
    best_key: tuple[int, int, int] | None = None
    for rect, dist, region in candidates:
        overlap = sum(_overlap_area(rect, obstacle) for obstacle in obs)
        key = (overlap, dist, region)
        if best_key is None or key < best_key:
            best_key = key
            best_rect = rect
            if overlap == 0 and dist == 0 and region == min(region_above, region_below, region_side_r, region_side_l):
                break
    if best_rect is not None:
        return best_rect
    left = max(target.left() + pad, min(target.left() + (target.width() - width) // 2, max_left))
    top = max(target.top() + pad, min(max_top, target.top() + pad))
    return QRect(left, top, width, height)


class SubtitleOverlay(QWidget):
    """置顶、鼠标穿透、不抢焦点的字幕覆盖层。"""

    def __init__(self) -> None:
        super().__init__(None, _WINDOW_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # 禁止 Qt 在 paintEvent 之前用系统调色板（浅色主题为白色）擦除背景，
        # 否则窗口重绘/缩放瞬间可能露出白底。
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._text = ""
        self._original = ""
        self._target: QRect | None = None
        self._source_rect: QRect | None = None
        self._obstacles: list[QRect] = []
        self._mode = "bilingual"
        self._font_px = 28
        self._auto_font = True
        self._bg_opacity = 0.78
        self._bottom_margin = 0.06
        self._max_width_ratio = 0.9
        self._padding_x = 18
        self._padding_y = 10
        self._native_ready = False
        self._font_family = "Microsoft YaHei UI"
        self._show_original = False
        self._prefer_side = False
        self._placed_once = False
        self.setGeometry(0, 0, 1, 1)

    # ------------------------------------------------------------------ 公共接口
    def _ensure_mapped(self) -> None:
        """映射覆盖层窗口（只做一次 show）。

        覆盖层窗口一旦映射就保持可见，不再随字幕出现/消失反复 show()/hide()：
        在无边框全屏游戏上，置顶分层窗口的显示/隐藏切换会触发系统合成模式切换，
        表现为游戏画面整屏闪白。没有字幕时只把内容重绘成全透明即可。
        """
        if not self._native_ready:
            self._native_ready = True
            make_overlay_window(int(self.winId()))
        if not self.isVisible():
            self.show()
            self.raise_()

    def prepare(self) -> None:
        """启动时预先映射为全透明小窗口，真正出现字幕时只更新内容与位置。"""
        self._text = ""
        self._original = ""
        self._placed_once = False
        self._ensure_mapped()
        self.update()

    def apply_style(
        self,
        *,
        mode: str = "bilingual",
        font_size: int = 0,
        bg_opacity: int = 78,
        bottom_margin: float = 0.06,
        max_width_ratio: float = 0.9,
    ) -> None:
        self._mode = mode if mode in {"bilingual", "replace"} else "bilingual"
        self._auto_font = int(font_size) <= 0
        if not self._auto_font:
            self._font_px = int(font_size)
        self._bg_opacity = max(0, min(100, int(bg_opacity))) / 100.0
        self._bottom_margin = float(bottom_margin)
        self._max_width_ratio = float(max_width_ratio)
        self._relayout()

    def set_target_rect(self, rect: QRect | None) -> None:
        """设置目标窗口客户区（物理屏幕像素）。"""
        if rect is None:
            had_content = bool(self._text or self._original)
            self._target = None
            self._source_rect = None
            self._obstacles = []
            self._text = ""
            self._original = ""
            self._placed_once = False
            if had_content and self.isVisible():
                self.update()
            return
        self.set_logical_target(self._to_logical_rect(rect))

    def set_source_rect(self, rect: QRect | QRectF | None) -> None:
        """设置 OCR 定位到的原文字幕框（物理屏幕像素），bilingual 模式下译文贴在其附近。"""
        if rect is None:
            self.set_logical_source(None)
            return
        self.set_logical_source(self._to_logical_rect(rect))

    def set_obstacles(self, rects: list[QRect | QRectF] | None) -> None:
        """设置需要避开的文字框（物理屏幕像素，含原字幕与画面上的其他文字）。"""
        logical = [self._to_logical_rect(rect) for rect in (rects or []) if rect is not None]
        self.set_logical_obstacles(logical)

    def set_preferred_side(self, prefer: bool) -> None:
        prefer = bool(prefer)
        if self._prefer_side != prefer:
            self._prefer_side = prefer
            self._relayout()

    def set_logical_target(self, rect: QRect | None) -> None:
        if rect is None:
            if self._target is not None:
                self._target = None
                self._relayout()
            return
        if self._target != rect:
            self._target = QRect(rect)
            self._relayout()

    def set_logical_source(self, rect: QRect | None) -> None:
        if self._source_rect != rect:
            self._source_rect = QRect(rect) if rect is not None else None
            self._relayout()

    def set_logical_obstacles(self, rects: list[QRect] | None) -> None:
        logical = [QRect(rect) for rect in (rects or []) if rect is not None and not rect.isEmpty()]
        if logical != self._obstacles:
            self._obstacles = logical
            self._relayout()

    @staticmethod
    def _to_logical_rect(rect: QRect | QRectF) -> QRect:
        """Win32 客户区/屏幕坐标是物理像素，Qt 控件坐标是逻辑像素；高 DPI 下按屏幕缩放换算。"""
        x, y, w, h = float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height())
        raw = QRect(round(x), round(y), max(1, round(w)), max(1, round(h)))
        screen = QGuiApplication.screenAt(raw.center()) or QGuiApplication.primaryScreen()
        if screen is None:
            return raw
        dpr = float(screen.devicePixelRatio()) or 1.0
        if abs(dpr - 1.0) < 1e-6:
            return raw
        return QRect(
            round(x / dpr),
            round(y / dpr),
            max(1, round(w / dpr)),
            max(1, round(h / dpr)),
        )

    @staticmethod
    def _to_logical(rect: QRect) -> QRect:
        return SubtitleOverlay._to_logical_rect(rect)

    def set_subtitle(self, text: str, original: str = "") -> None:
        text = (text or "").strip()
        if not text:
            self.clear_subtitle()
            return
        self._text = text
        self._original = original
        self._relayout()
        if self._target is not None and self._text:
            # 先设置 WS_EX_NOACTIVATE / TOOLWINDOW / TRANSPARENT，再显示，避免首次 show() 抢走游戏窗口焦点
            self._ensure_mapped()

    def update_scene(
        self,
        target: QRect | None,
        source: QRect | None,
        obstacles: list[QRect] | None,
        *,
        text: str,
        original: str = "",
        prefer_side: bool = False,
    ) -> None:
        """一次性更新目标窗口/原文位置/避让框/译文，只在真正变化时重排与刷新。"""
        text = (text or "").strip()
        new_target = QRect(target) if target is not None else None
        new_source = QRect(source) if source is not None else None
        new_obstacles = [QRect(r) for r in (obstacles or []) if r is not None and not r.isEmpty()]
        new_side = bool(prefer_side)
        old_target = self._target
        text_changed = self._text != text or self._original != original
        changed = (
            text_changed
            or old_target != new_target
            or self._source_rect != new_source
            or self._obstacles != new_obstacles
            or self._prefer_side != new_side
        )
        self._target = new_target
        self._source_rect = new_source
        self._obstacles = new_obstacles
        self._prefer_side = new_side
        self._text = text
        self._original = original
        if not text or new_target is None:
            self._text = ""
            self._original = ""
            self._placed_once = False
            if text_changed and self.isVisible():
                self.update()
            return
        need_relayout = changed or not self._placed_once
        # 译文没变时，如果现有位置仍然合法（窗口没动、没压到新障碍），就不要因为
        # OCR 框轻微抖动而移动/重绘浮层，避免字幕框跳动或闪烁。
        if (
            need_relayout
            and not text_changed
            and self._placed_once
            and old_target == new_target
            and self.isVisible()
            and self._geometry_still_valid()
        ):
            need_relayout = False
        if need_relayout:
            self._relayout()
            self._placed_once = True
        # 只做一次映射；之后保持可见，不再重复 show()/raise_()，避免全屏游戏合成切换闪白
        self._ensure_mapped()

    def _geometry_still_valid(self) -> bool:
        """当前浮层位置是否仍完全在目标窗口内，且没有压住原文字幕/其他文字框。"""
        if self._target is None:
            return False
        geo = self.geometry()
        if geo.isEmpty():
            return False
        pad = 2
        bounds = self._target.adjusted(pad, pad, -pad, -pad)
        if not bounds.contains(geo):
            return False
        obstacles = list(self._obstacles)
        if self._source_rect is not None and self._source_rect not in obstacles:
            obstacles.append(self._source_rect)
        for obstacle in obstacles:
            if _overlap_area(geo, obstacle) > 0:
                return False
        return True

    def clear_subtitle(self) -> None:
        had_content = bool(self._text or self._original)
        self._text = ""
        self._original = ""
        self._source_rect = None
        self._obstacles = []
        self._placed_once = False
        # 不隐藏窗口：重绘为全透明，避免窗口显示/隐藏切换引起整屏闪白；
        # 已经是空白的窗口不再 update()，避免 clear 时一次触发 24 个窗口重绘。
        if had_content and self.isVisible():
            self.update()

    def current_text(self) -> str:
        return self._text

    def current_mode(self) -> str:
        return self._mode

    # ------------------------------------------------------------------ 布局与绘制
    def _current_font(self) -> QFont:
        font = QFont(self._font_family)
        font.setBold(True)
        font.setPixelSize(max(12, int(self._font_px)))
        font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        return font

    def _relayout(self) -> None:
        if self._target is None or not self._text:
            # 文本为空时 clear_subtitle() 已负责重绘；只有“文本还在但目标窗口没了”
            # 才需要再刷新一次清掉旧画面。
            if self.isVisible() and self._text:
                self.update()
            return
        target = self._target
        if self._auto_font:
            self._font_px = max(16, min(52, int(target.height() * 0.043)))
        font = self._current_font()
        metrics = QFontMetrics(font)
        # 宽度随译文长度自适应：短译文（菜单项/按钮）只占一小块，方便放在英文旁边
        max_width = max(140, min(int(target.width() * self._max_width_ratio), 1600))
        natural = max((metrics.horizontalAdvance(line) for line in self._text.splitlines()), default=80)
        natural += self._padding_x * 2 + 8
        min_width = max(96, int(target.width() * 0.07))
        width = max(min_width, min(max_width, natural))
        text_width = max(80, width - self._padding_x * 2)
        flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        bounds = metrics.boundingRect(QRect(0, 0, text_width, 10000), flags, self._text)
        height = max(metrics.height(), bounds.height()) + self._padding_y * 2
        height = min(height, int(target.height() * 0.45))
        geo = compute_overlay_geometry(
            target,
            width,
            height,
            self._source_rect,
            self._obstacles,
            mode=self._mode,
            bottom_margin=self._bottom_margin,
            prefer_side=self._prefer_side,
        )
        if geo != self.geometry():
            self.setGeometry(geo)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        if not self._text or self._target is None:
            # 窗口保持映射时用全透明清空内容，确保没有字幕时不残留上一帧文字或白底
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), QColor(0, 0, 0, 0))
            painter.end()
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        rect = QRectF(self.rect())
        if self._bg_opacity > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, int(255 * self._bg_opacity)))
            painter.drawRoundedRect(rect, 10, 10)

        font = self._current_font()
        painter.setFont(font)
        text_rect = rect.adjusted(self._padding_x, self._padding_y, -self._padding_x, -self._padding_y)
        flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

        # 先画黑色描边，再画白色正文，保证在亮色游戏画面上也清晰
        outline = max(2, int(self._font_px * 0.09))
        painter.setPen(QPen(QColor(0, 0, 0, 235)))
        for dx in (-outline, 0, outline):
            for dy in (-outline, 0, outline):
                if dx == 0 and dy == 0:
                    continue
                painter.drawText(text_rect.translated(dx, dy), flags, self._text)
        painter.setPen(QPen(QColor(255, 255, 255)))
        painter.drawText(text_rect, flags, self._text)
        painter.end()


class SubtitleOverlayManager:
    """管理多个字幕覆盖层：每个文本块一个译文框，彼此避让且避开所有原文文字框。"""

    def __init__(self) -> None:
        self._overlays: list[SubtitleOverlay] = []
        self._style = {
            "mode": "bilingual",
            "font_size": 0,
            "bg_opacity": 78,
            "bottom_margin": 0.06,
            "max_width_ratio": 0.9,
        }
        self._target: QRect | None = None
        self._items: list[dict] = []
        self._obstacles: list[tuple[float, float, float, float]] = []
        self._active: list[tuple[dict, SubtitleOverlay]] = []
        self._scene_key: tuple | None = None

    # ------------------------------------------------------------------ 公共接口
    def apply_style(
        self,
        *,
        mode: str = "bilingual",
        font_size: int = 0,
        bg_opacity: int = 78,
        bottom_margin: float = 0.06,
        max_width_ratio: float = 0.9,
    ) -> None:
        self._style = {
            "mode": mode if mode in {"bilingual", "replace"} else "bilingual",
            "font_size": int(font_size),
            "bg_opacity": int(bg_opacity),
            "bottom_margin": float(bottom_margin),
            "max_width_ratio": float(max_width_ratio),
        }
        for overlay in self._overlays:
            overlay.apply_style(**self._style)
        self._relayout()

    def prepare(self, count: int = 24) -> None:
        """启动时预先创建并映射覆盖层窗口（全透明），之后只更新内容，不再显示/隐藏窗口。

        覆盖层窗口数量在启动时一次备好，避免游戏过程中新建/首次显示窗口触发全屏白闪。
        """
        count = max(1, int(count))
        for index in range(count):
            self._ensure_overlay(index).prepare()

    def set_target_rect(self, rect: QRect | None) -> None:
        if rect is None:
            self._target = None
            self.clear()
            return
        rect = QRect(rect)
        if self._target != rect:
            self._target = rect
            self._relayout()

    def set_scene(
        self,
        target: QRect | None,
        items: list[dict] | None,
        obstacles: list[tuple[float, float, float, float]] | None = None,
    ) -> None:
        """设置目标窗口（物理像素）以及当前要显示的所有译文块。

        ``items`` 每项：``{"original", "translated", "source": (x1,y1,x2,y2) 比例, "kind"}``；
        ``obstacles`` 为所有 OCR 文字框相对客户区的比例。
        场景未变化时直接返回，避免高频重复布局与置顶刷新。
        """
        if target is None:
            self._target = None
            self._scene_key = None
            self.clear()
            return
        target_rect = QRect(target)
        clean_items = [dict(item) for item in (items or []) if str(item.get("translated") or "").strip()]
        clean_obstacles = list(obstacles or [])
        key = (
            target_rect.x(),
            target_rect.y(),
            target_rect.width(),
            target_rect.height(),
            tuple(
                (
                    str(item.get("translated") or ""),
                    str(item.get("original") or ""),
                    str(item.get("kind") or ""),
                    _box_key(item.get("source")),
                )
                for item in clean_items
            ),
            tuple(_box_key(box) for box in clean_obstacles),
        )
        if key == self._scene_key:
            return
        self._scene_key = key
        self._target = target_rect
        self._items = clean_items
        self._obstacles = clean_obstacles
        self._relayout()

    def clear(self) -> None:
        if not self._items and not self._active and not self._obstacles:
            # 已经为空：不再通知所有透明覆盖层重绘
            self._scene_key = None
            return
        self._items = []
        self._obstacles = []
        self._active = []
        self._scene_key = None
        for overlay in self._overlays:
            overlay.clear_subtitle()

    def close(self) -> None:
        self.clear()
        for overlay in self._overlays:
            overlay.close()
        self._overlays = []

    def active_items(self) -> list[tuple[dict, SubtitleOverlay]]:
        return list(self._active)

    def visible_count(self) -> int:
        # 覆盖层窗口始终映射，真正“可见”按是否有字幕内容判断
        return sum(1 for _, overlay in self._active if overlay.current_text())

    # ------------------------------------------------------------------ 内部布局
    def _ensure_overlay(self, index: int) -> SubtitleOverlay:
        while len(self._overlays) <= index:
            overlay = SubtitleOverlay()
            overlay.apply_style(**self._style)
            self._overlays.append(overlay)
        return self._overlays[index]

    def _relayout(self) -> None:
        if self._target is None or not self._items:
            self._active = []
            for overlay in self._overlays:
                overlay.clear_subtitle()
            return
        target = self._target
        target_logical = SubtitleOverlay._to_logical_rect(target)
        left, top, width, height = target.x(), target.y(), target.width(), target.height()

        obstacles: list[QRect] = []
        for ratio in self._obstacles:
            try:
                x1, y1, x2, y2 = (float(v) for v in ratio)
            except (TypeError, ValueError):
                continue
            rect = QRectF(
                left + x1 * width,
                top + y1 * height,
                max(1.0, (x2 - x1) * width),
                max(1.0, (y2 - y1) * height),
            )
            obstacles.append(SubtitleOverlay._to_logical_rect(rect))

        indexed = list(enumerate(self._items))

        def sort_key(pair: tuple[int, dict]):
            idx, item = pair
            # 对话优先放置；其余保持 pipeline 的稳定顺序，避免 OCR 框面积抖动导致浮层互换
            return (0 if item.get("kind") == "dialogue" else 1, idx)

        ordered = [item for _, item in sorted(indexed, key=sort_key)]
        placed: list[QRect] = []
        active: list[tuple[dict, SubtitleOverlay]] = []
        for index, item in enumerate(ordered):
            overlay = self._ensure_overlay(index)
            source_logical: QRect | None = None
            src = item.get("source")
            if src:
                try:
                    x1, y1, x2, y2 = (float(v) for v in src)
                    source_rect = QRectF(
                        left + x1 * width,
                        top + y1 * height,
                        max(1.0, (x2 - x1) * width),
                        max(1.0, (y2 - y1) * height),
                    )
                    source_logical = SubtitleOverlay._to_logical_rect(source_rect)
                except (TypeError, ValueError):
                    source_logical = None
            overlay.update_scene(
                target_logical,
                source_logical,
                obstacles + placed,
                text=str(item.get("translated") or ""),
                original=str(item.get("original") or ""),
                prefer_side=item.get("kind") == "menu",
            )
            if overlay.current_text():
                placed.append(overlay.geometry())
            active.append((item, overlay))
        for overlay in self._overlays[len(ordered):]:
            overlay.clear_subtitle()
        self._active = active
