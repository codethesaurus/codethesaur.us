"""Tests for the management commands.

The two validator commands are the guardrail for everything under
`web/thesauruses/`, so each of their individual rules is exercised here against
a synthetic thesaurus tree rather than only against the real (always-valid) data.
"""
import json
import os
import shutil
import tempfile
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError, OutputWrapper
from django.test import SimpleTestCase, TestCase

from web.management.commands.validatelanginfofiles import (
    Command as ValidateLangInfoFilesCommand,
)
from web.management.commands.validatemetainfofile import (
    Command as ValidateMetaInfoCommand,
    _safe_joined_path,
)


from web.management.commands import validatelanginfofiles
from web.models import ThesaurusMetaInfo


class TestCommands(TestCase):
    def test_validatemetainfofile_command(self):
        out = StringIO()
        call_command('validatemetainfofile', stdout=out)
        self.assertIn('No errors found in meta_info.json.', out.getvalue())

    def test_validatelanginfofiles_command(self):
        out = StringIO()
        # This might take a while as it validates all files
        call_command('validatelanginfofiles', stdout=out)
        # It should at least finish without error and say something positive
        # Depending on the output of that command
        self.assertIn('no issues found', out.getvalue().lower())

    def test_validatelanginfofiles_reports_non_object_concepts(self):
        """A `concepts` value that is not an object is reported, not a crash."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lang_file = root / "langs" / "python" / "3" / "data_types.json"
            lang_file.parent.mkdir(parents=True)
            lang_file.write_text(
                json.dumps(
                    {
                        "meta": {
                            "language": "python",
                            "language_version": "3",
                            "language_name": "Python",
                        },
                        "concepts": [],
                    }
                ),
                encoding="utf-8",
            )

            err = StringIO()
            command = validatelanginfofiles.Command(stdout=StringIO(), stderr=err)
            command.thesauruses_path = root
            command.metainfo = ThesaurusMetaInfo()

            command.validate_language_file(lang_file)

            self.assertEqual(command.error_count, 1)
            self.assertIn("concepts", err.getvalue())    

    def test_generate_template_command(self):
        out = StringIO()
        test_lang = 'test_lang'
        test_version = '1.0'
        test_structure = 'data_types'

        # Ensure cleanup
        test_lang_dir = os.path.join('web', 'thesauruses', test_lang)
        if os.path.exists(test_lang_dir):
            shutil.rmtree(test_lang_dir)

        try:
            call_command(
                'generate_template',
                test_lang,
                test_structure,
                language_version=test_version,
                stdout=out
            )

            self.assertIn('Created template file', out.getvalue())

            # Verify file exists
            expected_file = os.path.join('web', 'thesauruses', test_lang, '1', f'{test_structure}.json')
            self.assertTrue(os.path.exists(expected_file))

        finally:
            # Cleanup
            if os.path.exists(test_lang_dir):
                shutil.rmtree(test_lang_dir)

    def test_generate_missing_templates_command(self):
        # Expect the command to invoke generate_template via call_command
        # rather than shelling out with os.system.
        test_lang = 'test_lang'
        test_version = '1.0'
        test_structure = 'data_types'

        test_lang_dir = os.path.join('web', 'thesauruses', test_lang)
        if os.path.exists(test_lang_dir):
            shutil.rmtree(test_lang_dir)

        meta_mock = Mock()
        meta_mock.languages = {test_lang: 'Test Lang'}
        meta_mock.structures = {test_structure: 'Data Types'}

        entry_mock = Mock()
        entry_mock.language_dir = os.path.join(
            'web', 'thesauruses', 'test_lang')
        entry_mock.versions.return_value = [test_version]

        try:
            with patch(
                'web.management.commands.generate_missing_templates.ThesaurusMetaInfo',
                return_value=meta_mock,
            ), patch(
                'web.management.commands.generate_missing_templates.ThesaurusEntry',
                return_value=entry_mock,
            ), patch(
                'web.management.commands.generate_missing_templates.call_command',
            ) as mock_call_command:
                call_command('generate_missing_templates', stdout=StringIO())

            mock_call_command.assert_called_once_with(
                'generate_template', test_lang, test_structure,
                language_version=test_version,
            )
        finally:
            if os.path.exists(test_lang_dir):
                shutil.rmtree(test_lang_dir)


class ValidateLangInfoFilesTestCase(SimpleTestCase):
    """Base class wiring the validator up to a throwaway thesaurus tree.

    The command resolves every path relative to `thesauruses_path` and reads the
    category/structure map off the meta info, so pointing both at a temp dir keeps
    these tests from touching (or depending on) the real thesaurus data.
    """

    category_structures = {
        "langs": {"data_types": "Data Types", "functions": "Functions"},
        "databases": {"queries": "Queries"},
    }

    def setUp(self):
        self.command = ValidateLangInfoFilesCommand()
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.command.thesauruses_path = self.root
        self.command.metainfo = SimpleNamespace(
            category_structures=self.category_structures
        )
        self.stdout = StringIO()
        self.stderr = StringIO()
        self.command.stdout = OutputWrapper(self.stdout)
        self.command.stderr = OutputWrapper(self.stderr)

    #: where a passing Python `data_types` file lives inside the temp tree
    data_types_path = "langs/python/3/data_types.json"

    @property
    def errors(self):
        # Windows renders relative paths with backslashes, so normalise before
        # asserting on them to keep the expectations identical across platforms.
        return self.stderr.getvalue().replace("\\", "/")

    @property
    def warnings(self):
        return self.stdout.getvalue().replace("\\", "/")

    def payload(self, **meta_overrides):
        """A language file that passes every rule, minus any `meta` overrides."""
        meta = {
            "language": "python",
            "language_version": "3",
            "language_name": "Python",
            "structure": "data_types",
        }
        meta.update(meta_overrides)
        return {"meta": meta, "concepts": {"boolean": {"code": "True"}}}

    def write(self, payload, relative_path=None):
        """Drop `payload` into the temp tree without validating it.

        `handle()` tests use this so the command's own walk is the only thing
        that increments the error and warning counters.

        :param payload: dict to serialise, a str for raw text, or bytes
        :param relative_path: where the file lands inside the temp tree
        :return: the absolute path of the written file
        """
        relative_path = relative_path or self.data_types_path
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, (bytes, bytearray)):
            path.write_bytes(payload)
        elif isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def validate(self, payload, relative_path=None):
        """Write `payload` into the temp tree and validate just that one file."""
        self.command.validate_language_file(self.write(payload, relative_path))


class ValidateLangInfoFilesRuleTests(ValidateLangInfoFilesTestCase):
    """One test per rule enforced by `validatelanginfofiles`."""

    def test_valid_file_reports_nothing(self):
        """the baseline: a well-formed file must not be flagged"""
        self.validate(self.payload())

        self.assertEqual(self.command.error_count, 0, self.errors)
        self.assertEqual(self.command.warning_count, 0, self.warnings)
        self.assertEqual(self.errors, "")
        self.assertEqual(self.warnings, "")

    def test_unparseable_json_is_an_error(self):
        """a syntax error in the file itself must be reported, not raised"""
        self.validate("{not valid json")

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("Failed to parse", self.errors)
        self.assertIn("langs/python/3/data_types.json", self.errors)

    def test_undecodable_file_is_an_error(self):
        """invalid UTF-8 is reported like a parse failure, not raised"""
        self.validate(b"\xff\xfe{}")

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("Failed to parse", self.errors)

    def test_empty_language_is_an_error(self):
        self.validate(self.payload(language=""))

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("has an empty `language` attribute", self.errors)

    def test_placeholder_language_id_is_an_error(self):
        """`language_id` is the scaffolded default and must never be committed"""
        self.validate(self.payload(language="language_id"))

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("has the default `language` attribute", self.errors)

    def test_language_must_match_its_directory(self):
        """the `meta` block has to agree with the directory the file lives in"""
        self.validate(self.payload(language="ruby"))

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("should be `python`", self.errors)

    def test_missing_language_version_is_an_error(self):
        self.validate(self.payload(language_version=""))

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("has an empty `language_version` attribute", self.errors)

    def test_placeholder_language_version_is_an_error(self):
        """`version.number` is the scaffolded default"""
        self.validate(self.payload(language_version="version.number"))

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("has the default `language_version` attribute", self.errors)

    def test_missing_language_name_is_an_error(self):
        self.validate(self.payload(language_name=""))

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("has an empty `language_name` attribute", self.errors)

    def test_placeholder_language_name_is_an_error(self):
        """both spellings of the scaffolded placeholder must be caught"""
        for placeholder in ("Human-Friendly ThesaurusEntry Name",
                            "Human-Readable ThesaurusEntry Name"):
            with self.subTest(placeholder=placeholder):
                self.setUp()
                self.validate(self.payload(language_name=placeholder))

                self.assertEqual(self.command.error_count, 1)
                self.assertIn(
                    "has the default `language_name` attribute", self.errors)

    def test_structure_must_match_its_filename(self):
        """`meta.structure` has to agree with the file it sits in.

        A `data_types.json` whose `meta.structure` says `functions` renders the
        wrong concept set under the wrong heading, and nothing else caught it.
        """
        self.validate(self.payload(structure="functions"))

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("`structure` attribute that should be `data_types`", self.errors)

    def test_missing_structure_is_an_error(self):
        self.validate(self.payload(structure=""))

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("has an empty `structure` attribute", self.errors)

    def test_matching_structure_is_not_flagged(self):
        """the baseline, so the new rule cannot fire on good data"""
        self.validate(self.payload(structure="data_types"))

        self.assertEqual(self.command.error_count, 0, self.errors)

    def test_structure_is_checked_against_its_own_filename(self):
        """a file placed under a different name is compared to that name"""
        self.validate(
            self.payload(structure="data_types"),
            relative_path="langs/python/3/functions.json",
        )

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("`structure` attribute that should be `functions`", self.errors)

    def test_categories_section_is_rejected_as_deprecated(self):
        """category names live in `_meta/`, never in a language file"""
        data = self.payload()
        data["categories"] = {"Numbers": {"boolean": "Boolean"}}
        self.validate(data)

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("has a `categories` section in it, which is now deprecated",
                      self.errors)

    def test_not_implemented_must_be_hyphenated(self):
        """`not_implemented` is silently ignored by the reader, so reject it"""
        data = self.payload()
        data["concepts"] = {"boolean": {"not_implemented": True}}
        self.validate(data)

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("has not_implemented (underscore)", self.errors)
        self.assertIn("not-implemented (hyphen)", self.errors)

    def test_code_and_not_implemented_together_are_errors(self):
        """a concept is either implemented or not, never both"""
        data = self.payload()
        data["concepts"] = {"boolean": {"code": "True", "not-implemented": True}}
        self.validate(data)

        self.assertEqual(self.command.error_count, 2)
        self.assertIn("should have `code` or `not-implemented`, not both",
                      self.errors)
        self.assertIn("has a `code` line that should be removed", self.errors)

    def test_concept_without_code_or_not_implemented_is_an_error(self):
        """a bare `comment` is not enough to mark a concept as answered"""
        data = self.payload()
        data["concepts"] = {"boolean": {"comment": "no example yet"}}
        self.validate(data)

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("is missing a needed `code` or `not-implemented` line",
                      self.errors)

    def test_empty_code_without_not_implemented_is_an_error(self):
        """empty `code` reads as 'not filled in yet', which needs the explicit flag"""
        data = self.payload()
        data["concepts"] = {"boolean": {"code": ""}}
        self.validate(data)

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("`code` is empty but there's no `not-implemented` either",
                      self.errors)

    def test_not_implemented_may_carry_a_comment(self):
        """the documented `not-implemented` + `comment` combination is valid"""
        data = self.payload()
        data["concepts"] = {
            "boolean": {"not-implemented": True, "comment": "no booleans"}
        }
        self.validate(data)

        self.assertEqual(self.command.error_count, 0, self.errors)
        self.assertEqual(self.command.warning_count, 0, self.warnings)

    def test_comments_plural_is_an_error(self):
        """`comments` is ignored by the reader, so it must be `comment`"""
        data = self.payload()
        data["concepts"] = {"boolean": {"code": "True", "comments": "a note"}}
        self.validate(data)

        self.assertEqual(self.command.error_count, 1)
        self.assertIn("has `comments` (plural) that should be `comment` (singular)",
                      self.errors)

    def test_unknown_concept_key_is_a_warning(self):
        """an unrecognised key is suspicious but not fatal"""
        data = self.payload()
        data["concepts"] = {"boolean": {"code": "True", "note": "extra"}}
        self.validate(data)

        self.assertEqual(self.command.error_count, 0, self.errors)
        self.assertEqual(self.command.warning_count, 1)
        self.assertIn("has a line `note` that's unknown", self.warnings)

    def test_name_key_on_a_concept_is_allowed(self):
        """generated scaffolds carry `name`, so it must not warn"""
        data = self.payload()
        data["concepts"] = {"boolean": {"name": "Boolean", "code": "True"}}
        self.validate(data)

        self.assertEqual(self.command.warning_count, 0, self.warnings)
        self.assertEqual(self.command.error_count, 0, self.errors)

    def test_structure_not_valid_for_category_is_an_error(self):
        """`queries` is a database structure and has no business under `langs`"""
        self.validate(self.payload(structure="queries"),
                      relative_path="langs/python/3/queries.json")

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("is in category `langs`, but `queries` is not a valid "
                      "structure for this category", self.errors)

    def test_database_structure_under_databases_is_valid(self):
        """the mirror image of the rule above must stay accepted"""
        self.validate(
            self.payload(language="mysql", language_name="MySQL",
                         structure="queries"),
            relative_path="databases/mysql/8/queries.json",
        )

        self.assertEqual(self.command.error_count, 0, self.errors)
        self.assertEqual(self.command.warning_count, 0, self.warnings)

    def test_every_broken_concept_is_reported(self):
        """one pass must surface every bad concept, not just the first"""
        data = self.payload()
        data["concepts"] = {
            "good": {"code": "ok"},
            "no_code": {"comment": "nothing here"},
            "empty_code": {"code": ""},
            "plural": {"code": "ok", "comments": "a note"},
        }
        self.validate(data)

        self.assertEqual(self.command.error_count, 3, self.errors)
        for concept_id in ("no_code", "empty_code", "plural"):
            with self.subTest(concept=concept_id):
                self.assertIn(f"ID: `{concept_id}`", self.errors)


class ValidateLangInfoFilesHandleTests(ValidateLangInfoFilesTestCase):
    """The directory walk and the pass/fail reporting in `handle()`."""

    metainfo_patch = (
        'web.management.commands.validatelanginfofiles.ThesaurusMetaInfo'
    )

    def _metainfo(self):
        return SimpleNamespace(category_structures=self.category_structures)

    def test_handle_accepts_a_clean_tree(self):
        self.validate(self.payload())

        with patch(self.metainfo_patch, return_value=self._metainfo()):
            self.command.handle()

        self.assertEqual(self.command.error_count, 0, self.errors)
        self.assertIn("No issues found.", self.stdout.getvalue())

    def test_handle_raises_and_summarises_errors(self):
        """a broken file must fail the command, not just print"""
        self.write(self.payload(language=""))

        with patch(self.metainfo_patch, return_value=self._metainfo()):
            with self.assertRaises(CommandError) as cm:
                self.command.handle()

        self.assertIn("1 errors found", str(cm.exception))
        self.assertIn("1 errors found.", self.stdout.getvalue())

    def test_handle_reports_warnings_without_failing(self):
        """warnings are advisory, so the command must still succeed"""
        data = self.payload()
        data["concepts"] = {"boolean": {"code": "True", "note": "extra"}}
        self.write(data)

        with patch(self.metainfo_patch, return_value=self._metainfo()):
            self.command.handle()

        self.assertEqual(self.command.error_count, 0, self.errors)
        self.assertIn("1 warnings found.", self.stdout.getvalue())
        self.assertNotIn("No issues found.", self.stdout.getvalue())

    def test_handle_ignores_files_it_should_not_validate(self):
        """`_meta/`, stray files and non-JSON siblings are not language files"""
        broken = self.payload(language="")
        self.write(broken)
        self.write(broken, "_meta/data_types.json")
        self.write("{not json", "langs/python/3/notes.txt")
        self.write("{not json", "langs/data_types.json")
        self.write("{not json", "langs/python/README.md")
        self.write("{not json", "langs/python/3/README.md")

        with patch(self.metainfo_patch, return_value=self._metainfo()):
            with self.assertRaises(CommandError):
                self.command.handle()

        # only langs/python/3/data_types.json was validated
        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("langs/python/3/data_types.json", self.errors)
        self.assertNotIn("_meta", self.errors)
        self.assertNotIn("notes.txt", self.errors)


class SafeJoinedPathTests(SimpleTestCase):
    """`_safe_joined_path` is the traversal guard for both validator commands."""

    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.base = Path(temp_dir.name)
        self.root = self.base / "thesauruses"
        self.root.mkdir()

    def test_path_inside_root_is_returned(self):
        resolved = _safe_joined_path(self.root, "langs")

        self.assertIsNotNone(resolved)
        self.assertEqual(Path(resolved), self.root / "langs")

    def test_nested_path_inside_root_is_returned(self):
        resolved = _safe_joined_path(self.root, "langs", "python", "3")

        self.assertIsNotNone(resolved)
        self.assertEqual(Path(resolved), self.root / "langs" / "python" / "3")

    def test_root_itself_is_returned(self):
        """an empty part list resolves to root, which is inside root"""
        self.assertEqual(Path(_safe_joined_path(self.root)), self.root)

    def test_parent_traversal_is_rejected(self):
        self.assertIsNone(_safe_joined_path(self.root, ".."))

    def test_multi_level_traversal_is_rejected(self):
        self.assertIsNone(_safe_joined_path(self.root, "langs", "..", "..", "etc"))

    def test_sibling_sharing_the_root_prefix_is_rejected(self):
        """`thesauruses_evil` starts with the root string but is not inside it"""
        (self.base / "thesauruses_evil").mkdir()

        self.assertIsNone(_safe_joined_path(self.root, "..", "thesauruses_evil"))

    def test_sibling_sharing_the_root_prefix_as_a_named_part_is_rejected(self):
        self.assertIsNone(_safe_joined_path(self.root, "../thesauruses_evil"))


class ValidateMetaInfoFileTestCase(SimpleTestCase):
    """Base class wiring `validatemetainfofile` up to a throwaway thesaurus tree.

    `handle()` builds its own `ThesaurusMetaInfo`, so the check_* tests set
    `command.metainfo` directly while the handle tests patch the constructor.
    """

    metainfo_patch = 'web.management.commands.validatemetainfofile.ThesaurusMetaInfo'

    #: a self-consistent single-category, single-language meta info
    categories = {"langs": "Programming Languages"}
    languages = {"python": "Python"}
    structures = {"data_types": "Data Types"}

    def setUp(self):
        self.command = ValidateMetaInfoCommand()
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.command.thesauruses_path = self.root
        self.command.meta_path = self.root / "_meta"
        self.command.metainfo = self.metainfo()
        self.stdout = StringIO()
        self.stderr = StringIO()
        self.command.stdout = OutputWrapper(self.stdout)
        self.command.stderr = OutputWrapper(self.stderr)

    def metainfo(self, categories=None, languages=None, structures=None):
        return SimpleNamespace(
            categories=self.categories if categories is None else categories,
            languages=self.languages if languages is None else languages,
            structures=self.structures if structures is None else structures,
        )

    @property
    def errors(self):
        # Windows renders relative paths with backslashes, so normalise before
        # asserting on them to keep the expectations identical across platforms.
        return self.stderr.getvalue().replace("\\", "/")

    def build_tree(self, *relative_paths):
        """Create each given path (with empty JSON contents) under the temp root."""
        for relative_path in relative_paths:
            path = self.root / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}", encoding="utf-8")

    def build_dirs(self, *relative_paths):
        """Create each given path as a directory under the temp root."""
        for relative_path in relative_paths:
            (self.root / relative_path).mkdir(parents=True, exist_ok=True)

    def build_valid_tree(self):
        """The smallest tree that passes every check."""
        self.build_tree(
            "_meta/data_types.json",
            "langs/python/3/data_types.json",
        )


class ValidateMetaInfoDirectoryTests(ValidateMetaInfoFileTestCase):
    """`check_category_directories` and `check_thesaurus_directories`."""

    def test_valid_tree_reports_nothing(self):
        self.build_valid_tree()

        self.command.check_category_directories()
        self.command.check_thesaurus_directories()

        self.assertEqual(self.command.error_count, 0, self.errors)

    def test_unlisted_category_directory_is_an_error(self):
        """a directory on disk that no category claims is almost always a typo"""
        self.build_tree("langs/python/3/data_types.json")
        self.command.metainfo = self.metainfo(categories={})

        self.command.check_category_directories()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("exists but `langs` is not listed as a category", self.errors)

    def test_category_without_a_directory_is_an_error(self):
        """a category in meta_info.json with no data behind it"""
        self.build_dirs("langs")
        self.command.metainfo = self.metainfo(
            categories={"langs": "Programming Languages", "databases": "Databases"}
        )

        self.command.check_category_directories()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("Category `databases` is listed in `meta_info.json` but "
                      "directory", self.errors)

    def test_category_escaping_the_thesauruses_dir_is_an_error(self):
        """a category key must not be able to reach outside the data directory"""
        self.command.metainfo = self.metainfo(categories={"../../etc": "Escape"})

        self.command.check_category_directories()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("Category `../../etc` in `meta_info.json` escapes the "
                      "thesauruses directory", self.errors)

    def test_unlisted_language_directory_is_an_error(self):
        """data for a language meta_info.json has never heard of"""
        self.build_tree(
            "_meta/data_types.json",
            "langs/ruby/3/data_types.json",
        )

        self.command.check_thesaurus_directories()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("exists but ruby is not listed as a language", self.errors)

    def test_version_that_is_a_file_is_an_error(self):
        """a stray file where a version directory belongs"""
        self.build_tree(
            "_meta/data_types.json",
            "langs/python/3/data_types.json",
            "langs/python/README.md",
        )

        self.command.check_thesaurus_directories()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("is a file but a directory for a version was expected",
                      self.errors)

    def test_file_inside_a_category_directory_is_skipped(self):
        """a stray file where a language directory belongs is ignored, not flagged"""
        self.build_tree(
            "_meta/data_types.json",
            "langs/python/3/data_types.json",
            "langs/README.md",
        )

        self.command.check_thesaurus_directories()

        self.assertEqual(self.command.error_count, 0, self.errors)

    def test_unknown_concept_filename_is_an_error(self):
        """structure files must correspond to a `_meta` file"""
        self.build_tree(
            "_meta/data_types.json",
            "langs/python/3/bogus.json",
        )

        self.command.check_thesaurus_directories()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("is not a valid concept filename", self.errors)


class ValidateMetaInfoConsistencyTests(ValidateMetaInfoFileTestCase):
    """`check_meta_info_consistency` and `check_meta_files_consistency`."""

    def test_language_without_any_directory_is_an_error(self):
        """a language offered by the site with no data behind it"""
        self.build_tree(
            "_meta/data_types.json",
            "langs/python/3/data_types.json",
        )
        self.command.metainfo = self.metainfo(
            languages={"python": "Python", "cobol": "COBOL"}
        )

        self.command.check_meta_info_consistency()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("COBOL is listed as a language in `meta_info.json` but no "
                      "directory for it was found", self.errors)

    def test_language_directory_in_any_category_counts(self):
        """the search spans every category, not just `langs`"""
        self.build_tree(
            "_meta/queries.json",
            "databases/mysql/8/queries.json",
        )
        self.command.metainfo = self.metainfo(
            categories={"databases": "Databases"},
            languages={"mysql": "MySQL"},
            structures={"queries": "Queries"},
        )

        self.command.check_meta_info_consistency()

        self.assertEqual(self.command.error_count, 0, self.errors)

    def test_unlisted_meta_file_is_an_error(self):
        """an orphaned `_meta` file that no structure key claims"""
        self.build_tree("_meta/data_types.json", "_meta/bogus.json")

        self.command.check_meta_files_consistency()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("_meta/bogus.json` is not listed as a structure in "
                      "`meta_info.json`", self.errors)

    def test_structure_without_a_meta_file_is_an_error(self):
        """a structure offered by the site with no `_meta` definition"""
        self.build_tree("_meta/data_types.json")
        self.command.metainfo = self.metainfo(
            structures={"data_types": "Data Types", "io": "Input/Output"}
        )

        self.command.check_meta_files_consistency()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("io is listed as a structure in `meta_info.json` but the",
                      self.errors)
        self.assertIn("file doesn't exist", self.errors)

    def test_structure_escaping_the_meta_dir_is_an_error(self):
        """a structure key must not be able to read outside `_meta`"""
        self.build_tree("_meta/data_types.json")
        self.command.metainfo = self.metainfo(
            structures={"data_types": "Data Types", "../../secrets": "Escape"}
        )

        self.command.check_meta_files_consistency()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("its path escapes the _meta directory", self.errors)

    def test_non_json_file_in_meta_is_ignored(self):
        """only `.json` files are structure definitions"""
        self.build_tree("_meta/data_types.json", "_meta/README.md")

        self.command.check_meta_files_consistency()

        self.assertEqual(self.command.error_count, 0, self.errors)


class ValidateMetaInfoHandleTests(ValidateMetaInfoFileTestCase):
    """The pass/fail reporting in `handle()`."""

    def test_handle_accepts_a_valid_tree(self):
        self.build_valid_tree()

        with patch(self.metainfo_patch, return_value=self.metainfo()):
            self.command.handle()

        self.assertEqual(self.command.error_count, 0, self.errors)
        self.assertIn("No errors found in meta_info.json.", self.stdout.getvalue())

    def test_handle_raises_and_reports_every_error(self):
        """all four checks run, so one broken tree can produce several errors"""
        self.build_tree(
            "_meta/data_types.json",
            "langs/ruby/3/bogus.json",
        )

        with patch(self.metainfo_patch, return_value=self.metainfo()):
            with self.assertRaises(CommandError) as cm:
                self.command.handle()

        self.assertIn("errors found", str(cm.exception))
        errors = self.errors
        self.assertIn("ruby is not listed as a language", errors)
        self.assertIn("Python is listed as a language", errors)
        self.assertIn("bogus.json` is not a valid concept filename", errors)

    def test_handle_reports_a_missing_meta_directory(self):
        """a missing `_meta/` used to escape as a raw FileNotFoundError

        The validator is run in CI on every pull request, so a contributor who
        renamed or removed the directory should get the usual error summary
        rather than a traceback.
        """
        self.build_tree("langs/python/3/data_types.json")

        with patch(self.metainfo_patch, return_value=self.metainfo()):
            with self.assertRaises(CommandError) as cm:
                self.command.handle()

        self.assertIn("errors found", str(cm.exception))
        self.assertIn("_meta", self.errors)

    def test_check_thesaurus_directories_reports_a_missing_meta_directory(self):
        self.build_tree("langs/python/3/data_types.json")

        self.command.check_thesaurus_directories()

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("_meta", self.errors)

    def test_check_meta_files_consistency_reports_a_missing_meta_directory(self):
        self.build_tree("langs/python/3/data_types.json")

        self.command.check_meta_files_consistency()

        self.assertGreaterEqual(self.command.error_count, 1)
        self.assertIn("_meta", self.errors)