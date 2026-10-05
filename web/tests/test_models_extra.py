"""Edge cases in the thesaurus JSON parsing helpers."""
import os
import tempfile
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.db.utils import OperationalError
from django.test import TestCase, override_settings

from web.models import ThesaurusEntry

CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}


class TestModelsExtra(TestCase):
    def setUp(self):
        # a key no thesaurus directory uses, so these tests never touch real data
        self.entry = ThesaurusEntry("test_lang_for_concepts_only", "Test Language")
        self.entry.concepts = {
            "complete": {
                "code": "print(1)",
                "comment": "print one"
            },
            "code_only": {
                "code": "print(2)"
            },
            "comment_only": {
                "comment": "comment only"
            },
            "not_impl": {
                "not-implemented": True
            },
            "not_impl_with_comment": {
                "not-implemented": True,
                "comment": "not implemented yet"
            },
            "empty": {
                "code": ""
            }
        }

    def test_is_concept_complete(self):
        # complete: code + comment
        self.assertTrue(self.entry.is_concept_complete("complete"))
        # code_only: it has code, so it's "complete" per implementation (either code OR comment)
        self.assertTrue(self.entry.is_concept_complete("code_only"))
        # comment_only: it has comment, so it's "complete"
        self.assertTrue(self.entry.is_concept_complete("comment_only"))
        # empty: no code, no comment
        self.assertFalse(self.entry.is_concept_complete("empty"))
        # not_impl: explicitly marked as not-implemented, so it's "complete" knowledge
        self.assertTrue(self.entry.is_concept_complete("not_impl"))

    def test_has_any_implemented_in_category(self):
        # complete is implemented
        self.assertTrue(self.entry.has_any_implemented_in_category(["complete", "not_impl"]))
        # both not_impl and not_impl_with_comment are not-implemented
        self.assertFalse(self.entry.has_any_implemented_in_category(["not_impl", "not_impl_with_comment"]))

    def test_is_category_incomplete(self):
        # A category is incomplete if any of its implemented concepts is NOT complete (no code AND no comment)
        # "empty" has no code and no comment, so it's incomplete
        self.assertTrue(self.entry.is_category_incomplete(["complete", "empty"]))
        # "complete" and "not_impl" are both considered "complete" or don't contribute to incompleteness
        self.assertFalse(self.entry.is_category_incomplete(["complete", "not_impl"]))
        # Unknown concept also makes it incomplete
        self.assertTrue(self.entry.is_category_incomplete(["unknown_concept"]))

    def test_is_concept_complete_for_an_unknown_concept(self):
        # a concept the entry has never heard of is not "complete"
        self.assertFalse(self.entry.is_concept_complete("unknown_concept"))

    def test_concept_comment_joins_a_list(self):
        # "comment" is documented as a string, but real files carry lists
        self.entry.concepts["list_comment"] = {
            "code": "print(3)",
            "comment": ["first note", "second note"]
        }

        self.assertEqual(
            self.entry.concept_comment("list_comment"),
            "first note\nsecond note")

    def test_concept_comment_is_empty_when_absent(self):
        self.assertEqual(self.entry.concept_comment("code_only"), "")


class ThesaurusEntryVersionsTests(TestCase):
    def test_versions_is_empty_for_an_unsafe_language_key(self):
        """a key that could escape the thesaurus directory never gets a directory"""
        entry = ThesaurusEntry("../etc", "Escape Attempt")

        self.assertIsNone(entry.language_dir)
        self.assertEqual(entry.versions(), {})

    def test_versions_is_empty_for_a_language_with_no_directory(self):
        """a safe key with no directory on disk yields nothing rather than raising"""
        entry = ThesaurusEntry("definitely_not_a_language", "Nonexistent")

        self.assertEqual(entry.versions(), {})

    def test_versions_lists_the_version_directories(self):
        self.assertEqual(sorted(ThesaurusEntry("python", "Python").versions()), ["3"])

    def test_versions_ignores_loose_files(self):
        """only version directories count, so a stray README cannot become a version"""
        with tempfile.TemporaryDirectory() as language_dir:
            os.mkdir(os.path.join(language_dir, "3"))
            os.mkdir(os.path.join(language_dir, "4"))
            with open(os.path.join(language_dir, "README.md"), "w",
                      encoding="UTF-8") as readme:
                readme.write("not a version")

            entry = ThesaurusEntry("python", "Python")
            entry.language_dir = language_dir

            self.assertEqual(sorted(entry.versions()), ["3", "4"])

    def test_versions_is_empty_when_the_directory_vanishes(self):
        """a language directory removed after construction must not raise"""
        with tempfile.TemporaryDirectory() as language_dir:
            entry = ThesaurusEntry("python", "Python")
            entry.language_dir = language_dir

        self.assertEqual(entry.versions(), {})


@override_settings(CACHES=CACHES)
class ThesaurusEntryCacheTests(TestCase):
    """the cache is optional infrastructure, so a dead backend must not break loading"""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def record_cache_keys(self, loads):
        """Run each (key, version, structure) load with a stubbed cache and return
        the cache keys that were written, in order."""
        spy = Mock()
        spy.get.return_value = None
        with patch("web.models.cache", spy):
            for language_key, version, structure in loads:
                entry = ThesaurusEntry(language_key, language_key.title())
                entry.load_concepts(structure, version)

        return [call.args[0] for call in spy.set.call_args_list]

    def test_concepts_are_served_from_the_cache_on_a_repeat_load(self):
        """the whole point of the cache: a second load must not re-parse the file"""
        entry = ThesaurusEntry("python", "Python")
        entry.load_concepts("data_types", "3")
        self.assertIn("boolean", entry.concepts)

        with patch("web.models.json.load", side_effect=AssertionError("re-parsed")) as loader:
            entry.load_concepts("data_types", "3")

        loader.assert_not_called()
        self.assertIn("boolean", entry.concepts)

    def test_cache_key_separates_structures(self):
        """a collision here would silently serve one structure's data for another"""
        keys = self.record_cache_keys([
            ("python", "3", "data_types"),
            ("python", "3", "functions"),
        ])

        self.assertEqual(len(keys), 2)
        self.assertEqual(len(set(keys)), 2, "each structure needs its own cache key")

    def test_cache_key_separates_versions(self):
        """version names contain spaces, so this also pins the key sanitiser"""
        keys = self.record_cache_keys([
            ("javascript", "ECMAScript 2020", "data_types"),
            ("javascript", "ECMAScript 2023", "data_types"),
        ])

        self.assertEqual(len(set(keys)), 2, "each version needs its own cache key")

    def test_cache_key_separates_languages(self):
        keys = self.record_cache_keys([
            ("python", "3", "data_types"),
            ("ruby", "3", "data_types"),
        ])

        self.assertEqual(len(set(keys)), 2, "each language needs its own cache key")

    def test_cache_key_stays_within_the_memcached_character_set(self):
        """a cache key with spaces or colons would be rejected by memcached"""
        keys = self.record_cache_keys([
            ("javascript", "ECMAScript 2020", "data_types"),
        ])

        self.assertRegex(keys[0], r"^[0-9A-Za-z_.-]+$")

    def test_a_cache_read_failure_falls_back_to_the_file(self):
        entry = ThesaurusEntry("python", "Python")
        broken = Mock()
        broken.get.side_effect = OperationalError("cache is down")

        with patch("web.models.cache", broken):
            with self.assertLogs(level="WARNING") as logs:
                entry.load_concepts("data_types", "3")

        self.assertIn("boolean", entry.concepts)
        self.assertEqual(entry.version, "3")
        self.assertTrue(any("cache" in message for message in logs.output))

    def test_a_cache_write_failure_still_returns_concepts(self):
        """the write is best-effort, so a failure must not lose the parsed data"""
        entry = ThesaurusEntry("python", "Python")
        broken = Mock()
        broken.get.return_value = None
        broken.set.side_effect = OperationalError("cache is read-only")

        with patch("web.models.cache", broken):
            with self.assertLogs(level="WARNING") as logs:
                entry.load_concepts("data_types", "3")

        self.assertIn("boolean", entry.concepts)
        broken.set.assert_called_once()
        self.assertTrue(any("cache" in message for message in logs.output))

    def test_a_totally_broken_cache_still_loads(self):
        """both halves of the cache failing is the worst case, and still works"""
        entry = ThesaurusEntry("python", "Python")
        broken = Mock()
        broken.get.side_effect = OperationalError("cache is down")
        broken.set.side_effect = OperationalError("cache is down")

        with patch("web.models.cache", broken):
            with self.assertLogs(level="WARNING"):
                entry.load_concepts("data_types", "3")

        self.assertIn("boolean", entry.concepts)
