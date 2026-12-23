import json
import tempfile
import unittest
from pathlib import Path

from gamesub.profiles import (
    DEFAULT_PROFILE,
    create_profile,
    delete_profile,
    ensure_profile_store,
    legacy_term_cache_path,
    list_profiles,
    profile_path,
    rename_profile,
    sanitize_profile_name,
)
from gamesub.translator import TermCache

_SCOPE = "en|zh-CN|ai|ollama|http://127.0.0.1:11434|qwen2.5:1.5b|tencent"


class ProfileNameTests(unittest.TestCase):
    def test_sanitize_profile_name(self):
        self.assertEqual(sanitize_profile_name("兰斯7"), "兰斯7")
        self.assertEqual(sanitize_profile_name('a<b>:c/d\\e|f?g*h'), "a_b__c_d_e_f_g_h")
        self.assertEqual(sanitize_profile_name("  ...  "), "")
        self.assertEqual(sanitize_profile_name(""), "")
        self.assertEqual(sanitize_profile_name("CON"), "_CON")
        self.assertEqual(sanitize_profile_name("x" * 80), "x" * 48)

    def test_profile_path_uses_default_for_empty_or_unsafe(self):
        root = Path("R:/unused-root")
        self.assertEqual(profile_path("", root).name, "default.json")
        self.assertEqual(profile_path("A:B", root).name, "A_B.json")
        self.assertEqual(profile_path("兰斯 7", root).name, "兰斯 7.json")


class ProfileStoreTests(unittest.TestCase):
    def test_migrates_legacy_single_cache_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = legacy_term_cache_path(root)
            legacy.write_text(
                json.dumps(
                    {"en|zh-CN": {"hi": {"source": "Hi", "translation": "你好"}}},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            ensure_profile_store(root)
            migrated = profile_path(DEFAULT_PROFILE, root)
            self.assertTrue(migrated.is_file())
            self.assertEqual(
                json.loads(migrated.read_text(encoding="utf-8"))["en|zh-CN"]["hi"]["translation"],
                "你好",
            )
            self.assertFalse(legacy.exists())
            self.assertTrue((root / "term_cache.json.legacy.bak").is_file())
            self.assertEqual(list_profiles(root), [DEFAULT_PROFILE])

    def test_does_not_migrate_over_existing_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profiles = root / "profiles"
            profiles.mkdir()
            (profiles / "GameA.json").write_text('{"a": {}}\n', encoding="utf-8")
            legacy = legacy_term_cache_path(root)
            legacy.write_text('{"old": {}}\n', encoding="utf-8")
            ensure_profile_store(root)
            self.assertFalse(profile_path(DEFAULT_PROFILE, root).exists())
            self.assertTrue(legacy.exists())

    def test_create_list_rename_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(list_profiles(root), [DEFAULT_PROFILE])
            self.assertEqual(create_profile("兰斯7", root), "兰斯7")
            self.assertEqual(list_profiles(root), [DEFAULT_PROFILE, "兰斯7"])
            with self.assertRaises(FileExistsError):
                create_profile("兰斯7", root)
            with self.assertRaises(ValueError):
                create_profile("   ", root)
            self.assertEqual(rename_profile("兰斯7", "Rance 7", root), "Rance 7")
            self.assertFalse(profile_path("兰斯7", root).exists())
            self.assertTrue(profile_path("Rance 7", root).exists())
            create_profile("Other", root)
            with self.assertRaises(FileExistsError):
                rename_profile("Rance 7", "Other", root)
            with self.assertRaises(ValueError):
                rename_profile(DEFAULT_PROFILE, "Renamed", root)
            with self.assertRaises(ValueError):
                delete_profile(DEFAULT_PROFILE, root)
            delete_profile("Rance 7", root)
            delete_profile("Other", root)
            self.assertEqual(list_profiles(root), [DEFAULT_PROFILE])


class ProfileSwitchTests(unittest.TestCase):
    def test_term_cache_switch_path_swaps_entries_and_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ensure_profile_store(root)
            path_a = profile_path("GameA", root)
            path_b = profile_path("GameB", root)
            path_a.write_text("{}\n", encoding="utf-8")
            path_b.write_text("{}\n", encoding="utf-8")
            cache = TermCache(path=path_a)
            cache.put(_SCOPE, "Rance", "兰斯")
            cache.switch_path(path_b)
            self.assertIsNone(cache.get(_SCOPE, "Rance"))
            cache.put(_SCOPE, "Kou", "香")
            cache.switch_path(path_a)
            self.assertEqual(cache.get(_SCOPE, "Rance"), "兰斯")
            self.assertIsNone(cache.get(_SCOPE, "Kou"))
            cache.switch_path(path_b)
            self.assertEqual(cache.get(_SCOPE, "Kou"), "香")
            self.assertIsNone(cache.get(_SCOPE, "Rance"))
            cache.close()
            # 两个档案互不覆盖，分别落盘
            data_a = json.loads(path_a.read_text(encoding="utf-8"))
            data_b = json.loads(path_b.read_text(encoding="utf-8"))
            self.assertEqual(data_a[_SCOPE]["rance"]["translation"], "兰斯")
            self.assertNotIn("kou", data_a[_SCOPE])
            self.assertEqual(data_b[_SCOPE]["kou"]["translation"], "香")
            self.assertNotIn("rance", data_b[_SCOPE])

    def test_switch_path_to_missing_file_starts_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ensure_profile_store(root)
            path_a = profile_path("GameA", root)
            path_a.write_text("{}\n", encoding="utf-8")
            cache = TermCache(path=path_a)
            cache.put(_SCOPE, "Rance", "兰斯")
            missing = profile_path("GameB", root)
            cache.switch_path(missing)
            self.assertEqual(len(cache), 0)
            self.assertIsNone(cache.get(_SCOPE, "Rance"))
            cache.put(_SCOPE, "Kou", "香")
            self.assertTrue(missing.is_file())
            cache.close()


if __name__ == "__main__":
    unittest.main()
