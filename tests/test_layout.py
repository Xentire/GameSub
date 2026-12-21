import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from gamesub.overlay import SubtitleOverlayManager, compute_overlay_geometry  # noqa: E402
from gamesub.subtitle import (  # noqa: E402
    OcrItem,
    extract_subtitle_with_box,
    extract_text_blocks,
    is_ui_noise,
    ocr_boxes,
)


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


class TextBlockTests(unittest.TestCase):
    def test_splits_menu_rows_into_independent_blocks(self):
        items = [
            item("Start", 380, 450, 430, 468),
            item("Continue", 360, 482, 450, 510),
            item("Alice's Mansion", 332, 521, 479, 548),
            item("Credits", 368, 561, 440, 586),
            item("Exit Game", 353, 600, 456, 626),
        ]
        blocks = extract_text_blocks(items, frame_size=(802, 653))
        self.assertEqual(
            [b.text for b in blocks],
            ["Start", "Continue", "Alice's Mansion", "Credits", "Exit Game"],
        )
        self.assertTrue(all(b.kind == "menu" for b in blocks))

    def test_filters_ui_noise_and_keeps_dialogue(self):
        for noise in (
            "ConfigAutoSkip",
            "Auto",
            "Skip",
            "Config",
            "FPS 135 179 349|0200",
            "FPS200↓167↑2461",
            "FPS 199 ↓94 ↑4571T",
            "Discord",
            "ESC",
            "System Settings Help Skip Already Read Text[off](M)",
        ):
            self.assertTrue(is_ui_noise(noise), noise)
        self.assertFalse(is_ui_noise("Start"))
        self.assertFalse(is_ui_noise("G-Geez!"))
        self.assertFalse(is_ui_noise("FPS game"))

        items = [
            item("ConfigAutoSkip", 336, 508, 537, 542),
            item("Auto", 762, 549, 795, 563),
            item("Skip", 766, 571, 792, 587),
            item("G-Geez!", 224, 553, 310, 580),
            item("This is important, Nobunaga!", 225, 578, 516, 606),
        ]
        blocks = extract_text_blocks(items, frame_size=(802, 653))
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].text, "G-Geez! This is important, Nobunaga!")
        self.assertEqual(blocks[0].kind, "dialogue")

    def test_full_frame_finds_center_text_and_skips_logo(self):
        items = [
            item("SENGOKU", 40, 90, 768, 314, score=0.6),
            item("The thick fog was crowded with blurry figures.", 164, 329, 636, 358),
        ]
        blocks = extract_text_blocks(items, frame_size=(802, 653))
        self.assertEqual([b.text for b in blocks], ["The thick fog was crowded with blurry figures."])
        self.assertEqual(blocks[0].kind, "text")

    def test_far_apart_same_row_text_stays_separate_blocks(self):
        # 同一水平行但相距很远（左右两栏 HUD），不能拼成一块
        items = [
            item("HP 100/100", 40, 60, 190, 90),
            item("Day 12  Spring", 950, 60, 1140, 90),
        ]
        blocks = extract_text_blocks(items, frame_size=(1280, 720))
        self.assertEqual([b.text for b in blocks], ["HP 100/100", "Day 12 Spring"])

    def test_filters_fps_discord_and_mixed_chinese_from_real_screenshot(self):
        items = [
            item("FPS200↓167↑2461", 1719, 2, 1878, 19),
            item("ESC（取消）", 218, 57, 274, 77),
            item("第5级挑战案，级别1，回合5", 1747, 216, 1865, 233),
            item("Cursed Soul", 896, 378, 1026, 409),
            item("Souls beyond saving, even in Hell.", 578, 444, 934, 476),
            item("In exchange for power, your soul is eaten away.", 577, 565, 1074, 600),
            item("OK", 939, 706, 983, 744),
            item("Discord", 1650, 900, 1740, 930),
        ]
        blocks = extract_text_blocks(items, frame_size=(1920, 1080))
        self.assertEqual(
            [b.text for b in blocks],
            [
                "Cursed Soul",
                "Souls beyond saving, even in Hell.",
                "In exchange for power, your soul is eaten away.",
                "OK",
            ],
        )

    def test_full_frame_busy_scene_splits_every_text_independently(self):
        # 全屏扫描：HUD、任务提示、画面中间旁白、道具说明、菜单项全部各自成块
        items = [
            item("HP 100/100", 40, 34, 190, 64),
            item("Gold: 1250", 40, 76, 190, 106),
            item("Objective: Defend the gate", 40, 118, 360, 146),
            item("Day 12  Spring", 950, 34, 1140, 64),
            item("The thick fog was crowded with blurry figures.", 300, 310, 980, 348),
            item("Press E to interact", 500, 444, 770, 478),
            item("Sword of Dawn  Attack +15", 850, 276, 1150, 306),
            item("Start", 560, 530, 640, 562),
            item("Continue", 550, 570, 665, 602),
            item("Credits", 565, 610, 650, 642),
            item("Exit Game", 550, 650, 675, 682),
        ]
        blocks = extract_text_blocks(items, frame_size=(1280, 720))
        self.assertEqual(
            [b.text for b in blocks],
            [
                "HP 100/100",
                "Day 12 Spring",
                "Gold: 1250",
                "Objective: Defend the gate",
                "Sword of Dawn Attack +15",
                "The thick fog was crowded with blurry figures.",
                "Press E to interact",
                "Start",
                "Continue",
                "Credits",
                "Exit Game",
            ],
        )
        # 菜单短行保持 menu 类型，画面中间旁白保持 text 类型
        by_text = {b.text: b for b in blocks}
        self.assertEqual(by_text["Start"].kind, "menu")
        self.assertEqual(by_text["Exit Game"].kind, "menu")
        self.assertEqual(by_text["The thick fog was crowded with blurry figures."].kind, "text")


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

    def test_menu_item_placed_beside_source_when_rows_above_and_below(self):
        source = QRect(600, 300, 80, 24)
        obstacles = [
            source,
            QRect(580, 250, 120, 28),
            QRect(580, 350, 120, 28),
        ]
        rect = compute_overlay_geometry(
            self.TARGET, 120, 40, source, obstacles, prefer_side=True
        )
        for obstacle in obstacles:
            self.assertFalse(rect.intersects(obstacle))
        self.assertTrue(rect.right() < source.left() or rect.left() > source.right())


class OverlayManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_menu_items_each_get_overlay_without_overlap(self):
        target = QRect(100, 100, 1280, 720)
        rows = [
            ("Start", "开始游戏", (600, 300, 680, 324)),
            ("Continue", "继续游戏", (590, 342, 690, 370)),
            ("Alice's Mansion", "爱丽丝庄园", (570, 388, 710, 416)),
            ("Credits", "制作人员", (595, 434, 685, 460)),
            ("Exit Game", "退出游戏", (585, 478, 695, 506)),
        ]
        w, h = 1280, 720
        items = [
            {
                "original": text,
                "translated": translated,
                "source": (x1 / w, y1 / h, x2 / w, y2 / h),
                "kind": "menu",
            }
            for text, translated, (x1, y1, x2, y2) in rows
        ]
        obstacles = [item["source"] for item in items]

        manager = SubtitleOverlayManager()
        try:
            manager.set_scene(target, items, obstacles)
            self.app.processEvents()
            active = manager.active_items()
            self.assertEqual(len(active), 5)
            self.assertEqual(manager.visible_count(), 5)

            source_rects = [
                QRect(100 + x1, 100 + y1, x2 - x1, y2 - y1) for _, _, (x1, y1, x2, y2) in rows
            ]
            geos = [overlay.geometry() for _, overlay in active]
            for geo in geos:
                for source in source_rects:
                    self.assertFalse(geo.intersects(source), f"{geo.getRect()} overlaps {source.getRect()}")
            for i, geo in enumerate(geos):
                for other in geos[i + 1 :]:
                    self.assertFalse(geo.intersects(other), f"{geo.getRect()} overlaps {other.getRect()}")
        finally:
            manager.close()


if __name__ == "__main__":
    unittest.main()
