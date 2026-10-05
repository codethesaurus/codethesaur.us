"""Tests for the management commands.

The two validator commands are the guardrail for everything under
`web/thesauruses/`, so each of their individual rules is exercised here against
a synthetic thesaurus tree rather than only against the real (always-valid) data.
"""
import json
import os
import shutil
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
        self.validate(self.payload(), relative_path="langs/python/3/queries.json")

        self.assertEqual(self.command.error_count, 1, self.errors)
        self.assertIn("is in category `langs`, but `queries` is not a valid "
                      "structure for this category", self.errors)

    def test_database_structure_under_databases_is_valid(self):
        """the mirror image of the rule above must stay accepted"""
        self.validate(
            self.payload(language="mysql", language_name="MySQL"),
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