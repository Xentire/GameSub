import unittest

from gamesub.subtitle import (
    OcrItem,
    cjk_ratio,
    clean_ocr_text,
    clean_translation,
    extract_subtitle,
    is_ocr_garbage,
    is_same_subtitle,
    is_ui_noise,
    normalize_text,
    should_keep_text,
    similarity,
)


def item(text, x1, y1, x2, y2, score=0.95):
    return OcrItem(box=((x1, y1), (x2, y1), (x2, y2), (x1, y2)), text=text, score=score)


class SubtitleExtractionTests(unittest.TestCase):
    def test_merges_fragments_on_same_line(self):
        items = [
            item("Hold the", 100, 600, 220, 630),
            item("line!", 228, 600, 290, 630),
            item("Reinforcements are on their way!", 100, 640, 500, 670),
        ]
        text = extract_subtitle(items)
        self.assertEqual(text, "Hold the line! Reinforcements are on their way!")

    def test_filters_low_score_and_symbols(self):
        items = [
            item("Loading...", 100, 600, 260, 630, score=0.9),
            item("HP", 10, 10, 40, 30, score=0.3),
            item("123", 500, 600, 560, 630),
            item("+", 600, 600, 620, 630),
        ]
        text = extract_subtitle(items)
        self.assertEqual(text, "Loading...")

    def test_skips_chinese_when_target_is_chinese(self):
        items = [item("这是中文字幕", 100, 600, 400, 630), item("Press E to interact", 100, 650, 400, 680)]
        text = extract_subtitle(items, source_language="en", target_language="zh-CN")
        self.assertEqual(text, "Press E to interact")

    def test_deduplicates_repeated_lines(self):
        items = [item("Hello there.", 100, 600, 300, 630), item("Hello there.", 100, 640, 300, 670)]
        self.assertEqual(extract_subtitle(items), "Hello there.")

    def test_should_keep_text_rejects_noise(self):
        self.assertFalse(should_keep_text("123", 0.9))
        self.assertFalse(should_keep_text("A", 0.9))
        self.assertFalse(should_keep_text("ok", 0.2))
        self.assertTrue(should_keep_text("Hello world", 0.8))
        self.assertFalse(should_keep_text("TT86", 0.95))
        self.assertFalse(should_keep_text("FPS", 0.95))


class OcrGarbageFilterTests(unittest.TestCase):
    def test_rejects_stylized_font_garbage(self):
        samples = (
            "QRDIEIR",
            "SINKENG",
            "GGANANAGA",
            "COAGANAGAOGGAH",
            "TT86",
            "VY 83",
            "RBY HEROES",
            "NIlG",
            "AULING",
            "BAING",
            "MAUL",
            "HEAR",
            "SAAAAA",
            "TTTT",
            "aKGnY",
            "WTyu",
            "JNNENG",
        )
        for sample in samples:
            self.assertTrue(is_ocr_garbage(sample), sample)

    def test_keeps_real_dialogue_ui_names_and_ocr_glitches(self):
        samples = (
            "Hello, Rance",
            "Quigley, It's very strange.",
            "HoldRB to Run",
            "a'Rock'.",
            "G-Geez!",
            "Wouldn't dream of it!",
            "Spielfortsetzen",
            "Graficos",
            "VSync:On",
            "OK",
            "HP 100/100",
            "Hey Izzy",
            "Subtle miasma...",
            "Theeloth feelssmooth",
            "Uhhhhh, punch'em?",
            "Start a New Campaign",
            "Resume Game",
            "HEART HEROES",
        )
        for sample in samples:
            self.assertFalse(is_ocr_garbage(sample), sample)
        self.assertTrue(is_ui_noise("FPS"))
        self.assertTrue(is_ui_noise("FPS 199 ↓94 ↑4571T"))


class CleaningTests(unittest.TestCase):
    def test_clean_translation_strips_think_and_quotes(self):
        raw = "\x3cthink\x3e嗯，翻译一下\x3c/think\x3e\"守住！增援马上到！\""
        self.assertEqual(clean_translation(raw), "守住！增援马上到！")

    def test_clean_translation_strips_label(self):
        self.assertEqual(clean_translation("译文：你好，陌生人。"), "你好，陌生人。")

    def test_clean_translation_keeps_inner_quotes(self):
        self.assertEqual(clean_translation("他说“你好”。"), "他说“你好”。")

    def test_normalize_and_similarity(self):
        self.assertEqual(normalize_text("Hold the line!"), "holdtheline")
        self.assertTrue(is_same_subtitle("Hold the line!", "hold the line", 0.86))
        self.assertLess(similarity("Hold the line!", "The gate is locked."), 0.5)

    def test_clean_ocr_text_collapses_spaces(self):
        self.assertEqual(clean_ocr_text("  Hello   world \n"), "Hello world")

    def test_cjk_ratio(self):
        self.assertAlmostEqual(cjk_ratio("中文abc"), 2 / 5)
        self.assertEqual(cjk_ratio("abc"), 0.0)


if __name__ == "__main__":
    unittest.main()
