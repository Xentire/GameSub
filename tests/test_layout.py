import unittest

from PySide6.QtCore import QRect

from gamesub.overlay import compute_overlay_geometry
from gamesub.subtitle import OcrItem, extract_subtitle_with_box, ocr_boxes


def item(text, x1, y1, x2, y2, score=0.95):
    return OcrItem(box=((x1, y1), (x2, y1), (x2, y2), (x1, y2)), text=text, score=score)


class SubtitleBoxTests(unittest.TestCase):
    def test_returns_union_bbox_of_same_line_fragments(self):
        items = [
            item("Hold the", 100, 600, 220, 630),
            item("line!", 228, 600, 290, 630),
        ]
        text, bbox = extract_subtitle_with_box(items)
        self.assertEqual(text, "Hold the line!")
        self.assertEqual(bbox, (100, 600, 290, 630))

    def test_excludes_distant_hud_block_from_subtitle_text(self):
        items = [
            item("Press E to interact", 400, 520, 880, 560),
            item("Hold the line!", 300, 630, 980, 670),
        ]
        text, bbox = extract_subtitle_with_box(items)
        self.assertEqual(text, "Hold the line!")
        self.assertEqual(bbox, (300, 630, 980, 670))

    def test_merges_close_multiline_subtitle(self):
        items = [
            item("Hold the line!", 300, 620, 980, 655),
            item("Reinforcements are coming.", 300, 662, 980, 697),
        ]
        text, bbox = extract_subtitle_with_box(items)
        self.assertEqual(text, "Hold the line! Reinforcements are coming.")
        self.assertEqual(bbox, (300, 620, 980, 697))

    def test_ocr_boxes_includes_filtered_items(self):
        items = [
            item("Press E", 400, 520, 500, 560),
            item("120 / 120", 900, 640, 1100, 670),
        ]
        boxes = ocr_boxes(items)
        self.assertEqual(len(boxes), 2)
        self.assertEqual(boxes[1], (900, 640, 1100, 670))


class OverlayGeometryTests(unittest.TestCase):
    TARGET = QRect(0, 0, 1280, 720)

    def test_bilingual_places_above_source_when_free(self):
        source = QRect(300, 620, 680, 40)
        rect = compute_overlay_geometry(self.TARGET, 1152, 58, source, [source])
        self.assertLessEqual(rect.bottom(), source.top() - 1)
        self.assertFalse(rect.intersects(source))
        self.assertAlmostEqual(rect.center().x(), source.center().x(), delta=2)

    def test_bilingual_avoids_hud_obstacle_above_subtitle(self):
        source = QRect(300, 630, 680, 40)
        hud = QRect(400, 520, 480, 40)
        rect = compute_overlay_geometry(self.TARGET, 1152, 58, source, [source, hud])
        self.assertFalse(rect.intersects(source))
        self.assertFalse(rect.intersects(hud))
        self.assertGreaterEqual(rect.top(), 4)
        self.assertLessEqual(rect.bottom(), 720 - 4)

    def test_bilingual_falls_back_below_when_no_room_above(self):
        source = QRect(300, 20, 680, 40)
        rect = compute_overlay_geometry(self.TARGET, 1152, 58, source, [source])
        self.assertGreaterEqual(rect.top(), source.bottom())
        self.assertFalse(rect.intersects(source))

    def test_replace_mode_keeps_bottom_anchor(self):
        source = QRect(300, 620, 680, 40)
        rect = compute_overlay_geometry(
            self.TARGET, 1152, 58, source, [source], mode="replace", bottom_margin=0.06
        )
        expected_top = 720 - int(720 * 0.06) - 58
        self.assertEqual(rect.top(), expected_top)

    def test_avoids_multiple_obstacles_when_free_spot_exists(self):
        source = QRect(300, 630, 680, 40)
        obstacles = [source, QRect(300, 560, 680, 40), QRect(300, 480, 680, 40)]
        rect = compute_overlay_geometry(self.TARGET, 1152, 58, source, obstacles)
        for obstacle in obstacles:
            self.assertFalse(rect.intersects(obstacle), f"{rect.getRect()} overlaps {obstacle.getRect()}")
        self.assertGreaterEqual(rect.top(), 4)
        self.assertLessEqual(rect.bottom(), 720 - 4)

    def test_obstacle_list_without_source_still_avoids_source(self):
        source = QRect(300, 630, 680, 40)
        rect = compute_overlay_geometry(self.TARGET, 1152, 58, source, [])
        self.assertFalse(rect.intersects(source))


if __name__ == "__main__":
    unittest.main()
