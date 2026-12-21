from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Iterable, Sequence

_THINK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_SPACE_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)
_QUOTE_PAIRS = {
    '"': '"',
    "'": "'",
    "“": "”",
    "‘": "’",
    "「": "」",
    "『": "』",
}
_LEADING_LABEL_RE = re.compile(r"^(?:译文|翻译|字幕|Translation|Chinese|English)\s*[:：]\s*", re.IGNORECASE)


@dataclass(slots=True)
class OcrItem:
    """一条 OCR 结果。box 为 4 个点的多边形（左上、右上、右下、左下）。"""

    box: tuple[tuple[float, float], ...]
    text: str
    score: float

    @classmethod
    def from_raw(cls, raw: Any) -> "OcrItem | None":
        """兼容 RapidOCR / onnxocr 的 ``[box, text, score]`` 输出。"""
        try:
            box, text, score = raw[0], raw[1], float(raw[2])
            points = tuple((float(point[0]), float(point[1])) for point in box)
            if len(points) < 2:
                return None
            return cls(box=points, text=str(text), score=score)
        except (TypeError, ValueError, IndexError):
            return None


@dataclass(slots=True)
class _Line:
    text: str
    score: float
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2.0

    @property
    def height(self) -> float:
        return max(1.0, self.y2 - self.y1)


@dataclass(slots=True)
class TextBlock:
    """一帧画面中可独立翻译的一块文字（一句对话、一个菜单项、一条提示等）。"""

    text: str
    bbox: tuple[float, float, float, float]
    kind: str = "text"  # dialogue=多行对话；menu=短单行文本（菜单项/按钮）；text=其他单行文本
    score: float = 0.0


# 游戏 UI 边框/按钮/调试信息等噪声，整块匹配才过滤，避免误伤正常台词
_UI_NOISE_COMPACT = {
    "auto",
    "skip",
    "config",
    "configautoskip",
    "autoskip",
    "skipconfig",
    "configskip",
    "systemsettingshelp",
    # 平台/按键/性能叠加层文字，不是游戏台词
    "esc",
    "discord",
    "steam",
    "overwolf",
    "nvidia",
    "geforce",
    "geforceexperience",
    "amd",
    "radeon",
    "obs",
    "obsstudio",
    "xboxgamebar",
    "gamebar",
    "msiafterburner",
    "rtss",
    "shadowplay",
}
_UI_NOISE_PATTERNS = (
    re.compile(r"^fps\s*[:：]?\s*\d", re.IGNORECASE),
    re.compile(r"^system\s+settings\s+help\b", re.IGNORECASE),
    re.compile(r"\bskip\s*already\s*read\s*text\b", re.IGNORECASE),
    re.compile(r"^already\s*read\s*text\b", re.IGNORECASE),
)


def _compact_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text).casefold())


def is_ui_noise(text: str) -> bool:
    """判断是否为游戏窗口边框、按钮、FPS 计数等不应翻译的 UI 噪声。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    compact = _compact_alnum(raw)
    if compact and (compact in _UI_NOISE_COMPACT or compact.startswith("configautoskip")):
        return True
    if compact.startswith("systemsettingshelp") or "skipalreadyreadtext" in compact:
        return True
    return any(pattern.search(raw) for pattern in _UI_NOISE_PATTERNS)


def _rect(box: Sequence[Sequence[float]]) -> tuple[float, float, float, float]:
    xs = [float(point[0]) for point in box]
    ys = [float(point[1]) for point in box]
    return min(xs), min(ys), max(xs), max(ys)


def _letters(text: str) -> list[str]:
    return [ch for ch in text if ch.isalpha()]


def cjk_ratio(text: str) -> float:
    letters = _letters(text)
    if not letters:
        return 0.0
    cjk = sum(1 for ch in letters if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff")
    return cjk / len(letters)


def latin_ratio(text: str) -> float:
    letters = _letters(text)
    if not letters:
        return 0.0
    latin = sum(1 for ch in letters if "a" <= ch.casefold() <= "z")
    return latin / len(letters)


def clean_ocr_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text))
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 0x20)
    return _SPACE_RE.sub(" ", text).strip()


def should_keep_text(
    text: str,
    score: float,
    *,
    min_score: float = 0.5,
    source_language: str = "en",
    target_language: str = "zh-CN",
) -> bool:
    """过滤 OCR 噪声，并跳过已经是目标语言的文本。"""
    if score < min_score:
        return False
    if not text:
        return False
    if is_ui_noise(text):
        return False
    letters = _letters(text)
    if len(letters) < 2:
        return False
    if all(ch.isdigit() for ch in text if not ch.isspace() and ch not in ".,:%+-"):
        return False

    source_is_zh = source_language.startswith("zh")
    target_is_zh = target_language.startswith("zh")
    if target_is_zh and not source_is_zh and cjk_ratio(text) >= 0.3:
        # 字幕/UI 本身已经带中文（包括 ESC（取消）这类中英混合），不需要再翻译
        return False
    if source_language == "en" and latin_ratio(text) < 0.5:
        # 英文源下过滤掉误识别出来的日文/俄文等噪声
        return False
    if source_language == "ja" and cjk_ratio(text) < 0.15 and latin_ratio(text) < 0.5:
        return False
    return True


def _collect_lines(
    items: Iterable[OcrItem],
    *,
    min_score: float,
    source_language: str,
    target_language: str,
    frame_size: tuple[int, int] | None = None,
) -> list[_Line]:
    frame_w, frame_h = frame_size if frame_size else (0, 0)
    lines: list[_Line] = []
    for item in items:
        text = clean_ocr_text(item.text)
        if not should_keep_text(
            text,
            item.score,
            min_score=min_score,
            source_language=source_language,
            target_language=target_language,
        ):
            continue
        x1, y1, x2, y2 = _rect(item.box)
        # 过大的艺术字/标题 logo 不是台词，避免整屏 OCR 时把游戏 logo 当字幕翻译
        if frame_h > 0 and (y2 - y1) > max(80.0, frame_h * 0.12):
            continue
        if frame_w > 0 and (x2 - x1) > frame_w * 0.9 and (y2 - y1) > frame_h * 0.08:
            continue
        lines.append(_Line(text=text, score=item.score, x1=x1, y1=y1, x2=x2, y2=y2))
    return lines


# 相邻两行间距小于该比例（相对行高）才视为同一段多行字幕；
# 菜单项/独立 HUD 行通过“短行列表”识别后各自成块。
_MERGE_GAP_RATIO = 0.35
_MAX_BLOCKS = 24
_MENU_END_PUNCT = ".!?。！？…,，;；:："
_MENU_MAX_CHARS = 28
_MENU_MAX_WORDS = 3


def _looks_like_menu_item(text: str) -> bool:
    """短、无句末标点的单行文本，可能是菜单项、按钮或独立 HUD 行。"""
    t = text.strip()
    if not t or len(t) > _MENU_MAX_CHARS:
        return False
    if t[-1] in _MENU_END_PUNCT:
        return False
    if cjk_ratio(t) >= 0.3:
        return sum(1 for ch in t if not ch.isspace()) <= 8
    return len(t.split()) <= _MENU_MAX_WORDS


def _is_menu_row_list(rows: list[tuple[str, tuple[float, float, float, float], float]], index: int) -> bool:
    """某行是否属于“多个短行垂直排列”的菜单/列表（上下邻行也是短行且间距小）。"""
    text, box, _ = rows[index]
    if not _looks_like_menu_item(text):
        return False
    x1, y1, x2, y2 = box
    height = max(1.0, y2 - y1)
    for other in (index - 1, index + 1):
        if other < 0 or other >= len(rows):
            continue
        o_text, o_box, _ = rows[other]
        if not _looks_like_menu_item(o_text):
            continue
        o_x1, o_y1, o_x2, o_y2 = o_box
        o_height = max(1.0, o_y2 - o_y1)
        gap = max(o_y1 - y2, y1 - o_y2)
        overlap_x = min(x2, o_x2) - max(x1, o_x1)
        min_width = max(1.0, min(x2 - x1, o_x2 - o_x1))
        if gap <= 1.2 * max(height, o_height) and overlap_x >= 0.2 * min_width:
            return True
    return False


def extract_text_blocks(
    items: Iterable[OcrItem],
    *,
    min_score: float = 0.5,
    source_language: str = "en",
    target_language: str = "zh-CN",
    frame_size: tuple[int, int] | None = None,
) -> list[TextBlock]:
    """把 OCR 结果整理成多个可独立翻译的文本块（按从上到下、从左到右排序）。

    - 过滤低置信度、纯数字/符号、已是目标语言、UI 噪声（FPS/ConfigAutoSkip 等）的文本
    - 同一水平行且距离近的碎片按 x 合并；同一行但相隔很远的文字（左右两栏 HUD）分开
    - 紧挨着的多行（双行字幕/对话）合并成一块 dialogue
    - 多个短行垂直排列（菜单项/按钮/独立 HUD 行）各自成块，便于分别翻译、分别显示
    """
    lines = _collect_lines(
        items,
        min_score=min_score,
        source_language=source_language,
        target_language=target_language,
        frame_size=frame_size,
    )
    if not lines:
        return []

    lines.sort(key=lambda line: (line.cy, line.x1))

    def same_row_fragment(line: _Line, group: list[_Line]) -> bool:
        for ref in group:
            overlap = min(line.y2, ref.y2) - max(line.y1, ref.y1)
            same_row = overlap >= 0.45 * min(line.height, ref.height) or abs(line.cy - ref.cy) <= 0.5 * max(
                line.height, ref.height
            )
            if not same_row:
                continue
            gap_x = max(line.x1 - ref.x2, ref.x1 - line.x2)
            if gap_x <= 2.5 * max(line.height, ref.height):
                return True
        return False

    groups: list[list[_Line]] = []
    for line in lines:
        for group in groups:
            if same_row_fragment(line, group):
                group.append(line)
                break
        else:
            groups.append([line])

    rows: list[tuple[str, tuple[float, float, float, float], float]] = []
    for group in groups:
        group.sort(key=lambda line: line.x1)
        parts = [group[0].text]
        for previous, current in zip(group, group[1:]):
            gap = current.x1 - previous.x2
            height = max(previous.height, current.height)
            separator = " " if gap > 0.25 * height else ""
            if cjk_ratio(previous.text[-1:] + current.text[:1]) > 0.5:
                separator = ""
            parts.append(separator + current.text)
        text = clean_ocr_text("".join(parts))
        if not text:
            continue
        bbox = (
            min(line.x1 for line in group),
            min(line.y1 for line in group),
            max(line.x2 for line in group),
            max(line.y2 for line in group),
        )
        rows.append((text, bbox, min(line.score for line in group)))

    rows.sort(key=lambda row: (row[1][1], row[1][0]))
    menu_flags = [_is_menu_row_list(rows, i) for i in range(len(rows))]

    blocks: list[list[tuple[int, str, tuple[float, float, float, float], float]]] = []
    for idx, row in enumerate(rows):
        if blocks:
            prev_idx, _prev_text, prev_box, _ = blocks[-1][-1]
            gap = row[1][1] - prev_box[3]
            line_height = min(prev_box[3] - prev_box[1], row[1][3] - row[1][1])
            # 水平方向要有较高重叠才认为是同一段的多行（避免把左右两栏、上下错位的文本拼在一起）
            overlap_x = min(prev_box[2], row[1][2]) - max(prev_box[0], row[1][0])
            min_width = max(1.0, min(prev_box[2] - prev_box[0], row[1][2] - row[1][0]))
            if (
                not menu_flags[idx]
                and not menu_flags[prev_idx]
                and gap <= _MERGE_GAP_RATIO * max(1.0, line_height)
                and overlap_x >= 0.5 * min_width
            ):
                blocks[-1].append((idx, row[0], row[1], row[2]))
                continue
        blocks.append([(idx, row[0], row[1], row[2])])

    result: list[TextBlock] = []
    for block in blocks:
        seen: set[str] = set()
        ordered: list[str] = []
        for _, text, _, _ in block:
            key = text.casefold()
            if key in seen:
                continue
            seen.add(key)
            ordered.append(text)
        if not ordered:
            continue
        bbox = (
            min(b[0] for _, _, b, _ in block),
            min(b[1] for _, _, b, _ in block),
            max(b[2] for _, _, b, _ in block),
            max(b[3] for _, _, b, _ in block),
        )
        text = clean_ocr_text(" ".join(ordered))
        if not text:
            continue
        if len(block) > 1:
            kind = "dialogue"
        elif len(text) <= 32:
            kind = "menu"
        else:
            kind = "text"
        result.append(TextBlock(text=text, bbox=bbox, kind=kind, score=min(s for _, _, _, s in block)))

    result.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
    if len(result) > _MAX_BLOCKS:
        # 极端画面文字很多时，保留面积较大的若干块，避免一帧翻译几十次
        result = sorted(result, key=lambda b: (b.bbox[2] - b.bbox[0]) * (b.bbox[3] - b.bbox[1]), reverse=True)[
            :_MAX_BLOCKS
        ]
        result.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
    return result


def extract_subtitle_with_box(
    items: Iterable[OcrItem],
    *,
    min_score: float = 0.5,
    source_language: str = "en",
    target_language: str = "zh-CN",
    frame_size: tuple[int, int] | None = None,
) -> tuple[str, tuple[float, float, float, float] | None]:
    """兼容旧接口：从文本块中取最靠下的一块作为字幕，返回 (文本, 外接框)。"""
    blocks = extract_text_blocks(
        items,
        min_score=min_score,
        source_language=source_language,
        target_language=target_language,
        frame_size=frame_size,
    )
    if not blocks:
        return "", None
    # 字幕通常在画面底部：取最靠下的一块（同高时取更宽的）
    best = max(blocks, key=lambda b: (b.bbox[3], b.bbox[2] - b.bbox[0]))
    return best.text, best.bbox


def ocr_boxes(items: Iterable[OcrItem]) -> list[tuple[float, float, float, float]]:
    """返回所有 OCR 文本框 (x1, y1, x2, y2)，用于覆盖层避让画面上的其他文字。"""
    boxes: list[tuple[float, float, float, float]] = []
    for item in items:
        try:
            boxes.append(_rect(item.box))
        except (TypeError, ValueError):
            continue
    return boxes


def extract_subtitle(
    items: Iterable[OcrItem],
    *,
    min_score: float = 0.5,
    source_language: str = "en",
    target_language: str = "zh-CN",
    frame_size: tuple[int, int] | None = None,
) -> str:
    """把 OCR 结果整理成一条字幕文本（只要文本，不要位置）。"""
    text, _ = extract_subtitle_with_box(
        items,
        min_score=min_score,
        source_language=source_language,
        target_language=target_language,
        frame_size=frame_size,
    )
    return text


def normalize_text(text: str) -> str:
    """用于比较的归一化：小写、去空白和标点。"""
    return _NON_WORD_RE.sub("", str(text).casefold())


def similarity(left: str, right: str) -> float:
    a = normalize_text(left)
    b = normalize_text(right)
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def is_same_subtitle(left: str, right: str, threshold: float = 0.86) -> bool:
    return similarity(left, right) >= threshold


def clean_translation(text: str) -> str:
    """清理模型输出：去思考块、去「译文：」前缀、去成对引号、去空行。"""
    text = _THINK_RE.sub("", str(text or "")).strip()
    if not text:
        return ""
    text = _LEADING_LABEL_RE.sub("", text).strip()
    if len(text) >= 2:
        closing = _QUOTE_PAIRS.get(text[0])
        if closing and text.endswith(closing):
            inner = text[1:-1].strip()
            # 只有当整句被同一对引号包住时才去掉，避免误伤「他说“你好”。」这类句子
            if closing not in inner[:1] and text[0] not in inner:
                text = inner
    lines = [_SPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    return "\n".join(lines).strip()
