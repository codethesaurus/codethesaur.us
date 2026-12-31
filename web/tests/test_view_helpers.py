"""Unit tests for the module-level helpers in `web.views`.

The pages themselves are covered end-to-end elsewhere, so these tests target the
functions the views are assembled from: parameter parsing, syntax highlighting,
concept-cell construction, and the analytics writers.
"""
from unittest.mock import patch

from django.db.utils import OperationalError
from django.http import QueryDict
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from web.models import LookupData, MissingLookup, SiteVisit, ThesaurusEntry
from web.views import (
    _sanitize_query_param,
    _sanitized_param,
    clean_concepts_parameters,
    concepts_data,
    format_code_for_display,
    format_placeholder_for_display,
    get_highlighter,
    pair_languages_with_concepts,
    store_lookup_info,
    store_missing_info,
    store_url_info,
)


def entry_with(concepts, key="python", name="Python"):
    """A `ThesaurusEntry` loaded straight from a concept dict, as the views see it."""
    entry = ThesaurusEntry(key, name)
    entry.concepts = concepts
    return entry


class SanitizeQueryParamTests(SimpleTestCase):
    """`_sanitize_query_param` guards what gets written to the analytics tables."""

    def test_none_passes_through(self):
        self.assertIsNone(_sanitize_query_param(None))

    def test_control_characters_become_spaces(self):
        """control characters would corrupt log records and the stored URL"""
        self.assertEqual(_sanitize_query_param("py\x00th\x7fon"), "py th on")

    def test_newlines_and_tabs_are_replaced(self):
        self.assertEqual(_sanitize_query_param("a\nb\tc"), "a b c")

    def test_value_is_truncated_to_200_characters(self):
        self.assertEqual(len(_sanitize_query_param("a" * 500)), 200)

    def test_surrounding_whitespace_is_stripped(self):
        self.assertEqual(_sanitize_query_param("  python  "), "python")

    def test_non_string_is_coerced(self):
        """query values are not guaranteed to be strings"""
        self.assertEqual(_sanitize_query_param(123), "123")

    def test_ordinary_value_is_unchanged(self):
        self.assertEqual(_sanitize_query_param("ECMAScript 2023"), "ECMAScript 2023")


class SanitizedParamTests(SimpleTestCase):
    """`_sanitized_param` is what the API views actually store.

    The views used to write `_sanitize_query_param(x) or x`, which looks like a
    safe default but is not: a value made entirely of control characters
    sanitizes to "", so the `or x` branch put the raw control characters
    straight back into the analytics tables.
    """

    def test_ordinary_value_is_sanitized(self):
        self.assertEqual(_sanitized_param("py th on"), "py th on")

    def test_all_control_characters_become_empty_not_the_raw_value(self):
        raw = "\x00\x01\x02\x1f"

        self.assertEqual(_sanitized_param(raw), "")
        self.assertNotEqual(_sanitized_param(raw), raw)

    def test_none_becomes_empty(self):
        """the fallback must not hand back None, which the DB columns reject"""
        self.assertEqual(_sanitized_param(None), "")

    def test_length_limit_still_applies(self):
        self.assertEqual(len(_sanitized_param("a" * 500)), 200)


class CleanConceptsParametersTests(SimpleTestCase):
    """`clean_concepts_parameters` is the only gate between a URL and the filesystem."""

    def _params(self, query):
        return QueryDict(query)

    def test_no_parameters_reports_both_errors(self):
        """an empty URL cannot be resolved, and both reasons must be reported"""
        entries, structure, errors = clean_concepts_parameters(self._params(""))

        self.assertEqual(entries, [])
        self.assertEqual(structure, "")
        self.assertEqual(len(errors), 2)
        self.assertIn("didn't specify a structure/concept", errors[0])
        self.assertIn("didn't specify any entries", errors[1])

    def test_missing_concept_reports_a_structure_error(self):
        """the entry is fine, so only the structure is at fault"""
        entries, structure, errors = clean_concepts_parameters(
            self._params("entry=python;3"))

        self.assertEqual(entries, [("python", "3")])
        self.assertEqual(structure, "")
        self.assertEqual(len(errors), 1)
        self.assertIn("didn't specify a structure/concept", errors[0])

    def test_missing_entries_reports_an_entry_error(self):
        entries, structure, errors = clean_concepts_parameters(
            self._params("concept=data_types"))

        self.assertEqual(entries, [])
        self.assertEqual(structure, "data_types")
        self.assertEqual(len(errors), 1)
        self.assertIn("didn't specify any entries", errors[0])

    def test_entry_without_a_version_resolves_to_none(self):
        """`load_entries` picks the newest version when none is given"""
        entries, _, errors = clean_concepts_parameters(
            self._params("concept=data_types&entry=python"))

        self.assertEqual(entries, [("python", None)])
        self.assertEqual(errors, [])

    def test_repeated_entry_parameters_are_ordered(self):
        """the first entry is the left-hand column, so order is significant"""
        entries, _, errors = clean_concepts_parameters(
            self._params("concept=data_types&entry=python;3&entry=java;17"))

        self.assertEqual(entries, [("python", "3"), ("java", "17")])
        self.assertEqual(errors, [])

    def test_legacy_lang_parameter_is_accepted(self):
        entries, _, errors = clean_concepts_parameters(
            self._params("concept=data_types&lang=python;3"))

        self.assertEqual(entries, [("python", "3")])
        self.assertEqual(errors, [])

    def test_legacy_lang1_and_lang2_parameters_are_accepted(self):
        entries, _, errors = clean_concepts_parameters(
            self._params("concept=data_types&lang1=python;3&lang2=java;17"))

        self.assertEqual(entries, [("python", "3"), ("java", "17")])
        self.assertEqual(errors, [])

    def test_entry_list_comes_before_legacy_parameters(self):
        """old links mixed with new ones must not silently swap the columns"""
        entries, _, _ = clean_concepts_parameters(
            self._params("entry=ruby;3&lang=python;3&lang1=java;17"))

        self.assertEqual(entries, [("ruby", "3"), ("python", "3"), ("java", "17")])

    def test_tags_are_stripped_from_an_entry(self):
        """the key is later used as a path component, so markup must not survive"""
        entries, _, _ = clean_concepts_parameters(
            self._params("concept=data_types&entry=<b>python;3</b>"))

        self.assertEqual(entries, [("python", "3")])

    def test_script_content_is_stripped_from_an_entry(self):
        entries, _, _ = clean_concepts_parameters(
            self._params("concept=data_types&entry=<script>alert()</script>python;3"))

        self.assertEqual(entries, [("alert()python", "3")])

    def test_ampersand_in_an_entry_does_not_corrupt_the_version(self):
        """the `;` separator must be found before HTML-escaping runs

        `escape()` turns `&` into `&amp;`, and that entity contains the very
        `;` used to separate key from version, so splitting after escaping
        truncates the key and promotes the rest to a version.
        """
        entries, _, _ = clean_concepts_parameters(
            self._params("concept=data_types&entry=a%26b"))

        self.assertEqual(entries, [("a&amp;b", None)])

    def test_quotes_in_an_entry_do_not_corrupt_the_version(self):
        """same escaping collision, via the `&quot;` entity"""
        entries, _, _ = clean_concepts_parameters(
            self._params("concept=data_types&entry=%22q%22%3B3"))

        self.assertEqual(entries, [("&quot;q&quot;", "3")])

    def test_structure_key_is_escaped(self):
        _, structure, _ = clean_concepts_parameters(
            self._params("concept=<b>data_types</b>&entry=python"))

        self.assertEqual(structure, "data_types")

    def test_version_with_empty_semicolon_part_is_kept_as_empty(self):
        """`python;` means "explicitly no version", which is falsy, not None"""
        entries, _, _ = clean_concepts_parameters(
            self._params("concept=data_types&entry=python;"))

        self.assertEqual(entries, [("python", "")])


class MissingParameterViewTests(TestCase):
    """The parameter errors must reach the user, not just the helper's return value."""

    def test_compare_with_no_query_string_lists_both_errors(self):
        response = self.client.get(reverse("compare"))

        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, "errormisc.html")
        self.assertContains(response, "didn&#x27;t specify a structure/concept", status_code=404)
        self.assertContains(response, "didn&#x27;t specify any entries", status_code=404)

    def test_reference_with_no_query_string_lists_both_errors(self):
        response = self.client.get(reverse("reference"))

        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, "errormisc.html")

    def test_compare_with_only_an_entry_lists_the_structure_error(self):
        response = self.client.get(reverse("compare") + "?entry=python")

        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "didn&#x27;t specify a structure/concept", status_code=404)
        self.assertNotContains(response, "didn&#x27;t specify any entries", status_code=404)


class GetHighlighterTests(SimpleTestCase):
    """`get_highlighter` maps a thesaurus key onto a Pygments lexer."""

    def test_known_language_gets_its_lexer(self):
        self.assertEqual(get_highlighter("python").name, "Python")

    def test_similar_lexer_mapping_is_applied(self):
        """`clips` is not a Pygments alias, so settings.SIMILAR_LEXERS bridges it"""
        lexer = get_highlighter("clips")

        self.assertEqual(lexer.name, "Prolog")

    def test_unknown_language_falls_back_to_plain_text(self):
        self.assertEqual(get_highlighter("notalanguage").name, "Text only")


class FormatCodeForDisplayTests(SimpleTestCase):
    """`format_code_for_display` returns highlighted HTML, or None to show a placeholder."""

    def test_unknown_concept_returns_none(self):
        entry = entry_with({"known": {"code": "x"}})

        self.assertIsNone(format_code_for_display("missing", entry))

    def test_implemented_concept_is_highlighted(self):
        entry = entry_with({"bool": {"code": "True"}})

        rendered = format_code_for_display("bool", entry)

        self.assertIn("highlight", rendered)
        self.assertIn("True", rendered)

    def test_not_implemented_concept_returns_none(self):
        entry = entry_with({"bool": {"not-implemented": True}})

        self.assertIsNone(format_code_for_display("bool", entry))

    def test_concept_without_a_code_key_returns_none(self):
        entry = entry_with({"bool": {"comment": "no example yet"}})

        self.assertIsNone(format_code_for_display("bool", entry))

    def test_empty_code_returns_none_rather_than_an_empty_code_block(self):
        """`{"code": ""}` is rejected by the validator, but not unreachable.

        Highlighting an empty string still produces the wrapper markup, so a
        cell with no example in it would render as an empty grey box instead
        of the placeholder the docstring promises.
        """
        entry = entry_with({"bool": {"code": ""}})

        self.assertIsNone(format_code_for_display("bool", entry))

    def test_not_implemented_wins_over_a_stray_code_line(self):
        """the validator rejects both fields at once, but the site may still
        be handed such a file, and `not-implemented` must still win"""
        entry = entry_with({"bool": {"code": "True", "not-implemented": True}})

        self.assertIsNone(format_code_for_display("bool", entry))

    def test_lexer_is_looked_up_when_not_supplied(self):
        """the view pre-fetches lexers, but the helper must stand on its own"""
        entry = entry_with({"bool": {"code": "True"}})

        with patch("web.views.get_highlighter", wraps=get_highlighter) as mocked:
            format_code_for_display("bool", entry)

        mocked.assert_called_once_with("python")

    def test_supplied_lexer_skips_the_lookup(self):
        entry = entry_with({"bool": {"code": "True"}})

        with patch("web.views.get_highlighter") as mocked:
            format_code_for_display("bool", entry, lexer=get_highlighter("python"))

        mocked.assert_not_called()


class FormatPlaceholderForDisplayTests(SimpleTestCase):
    """`format_placeholder_for_display` explains why a cell is empty."""

    def test_unknown_concept(self):
        entry = entry_with({"known": {"code": "x"}})

        self.assertEqual(
            format_placeholder_for_display("missing", entry),
            "No entry for this concept yet")

    def test_not_implemented_concept(self):
        entry = entry_with({"bool": {"not-implemented": True}})

        self.assertEqual(
            format_placeholder_for_display("bool", entry),
            "Not implemented in this language")

    def test_implemented_concept_with_nothing_in_it(self):
        entry = entry_with({"bool": {"code": ""}})

        self.assertEqual(format_placeholder_for_display("bool", entry), "No example yet")

    def test_comment_only_concept_has_no_placeholder(self):
        """a note is content, so the cell is not empty"""
        entry = entry_with({"bool": {"comment": "use a list"}})

        self.assertIsNone(format_placeholder_for_display("bool", entry))

    def test_concept_with_code_has_no_placeholder(self):
        entry = entry_with({"bool": {"code": "True"}})

        self.assertIsNone(format_placeholder_for_display("bool", entry))


class ConceptsDataTests(SimpleTestCase):
    """`concepts_data` builds the per-entry cells for one concept."""

    def entries(self):
        return [
            entry_with({"bool": {"code": "True"}}, "python", "Python"),
            entry_with({"bool": {"not-implemented": True}}, "lua", "Lua"),
        ]

    def test_one_cell_per_entry_in_order(self):
        result = concepts_data("bool", "Boolean", self.entries())

        self.assertEqual(result["key"], "bool")
        self.assertEqual(result["name"], "Boolean")
        self.assertEqual(len(result["data"]), 2)
        self.assertIn("True", result["data"][0]["code"])
        self.assertIsNone(result["data"][1]["code"])

    def test_every_cell_carries_code_comment_and_placeholder(self):
        result = concepts_data("bool", "Boolean", self.entries())

        for cell in result["data"]:
            self.assertEqual(set(cell), {"code", "comment", "placeholder"})

    def test_placeholder_describes_why_a_cell_is_empty(self):
        result = concepts_data("bool", "Boolean", self.entries())

        self.assertIsNone(result["data"][0]["placeholder"])
        self.assertEqual(
            result["data"][1]["placeholder"], "Not implemented in this language")

    def test_prefetched_lexers_are_paired_by_index(self):
        """a lexer from the wrong entry would highlight with the wrong language"""
        entries = self.entries()
        lexers = [get_highlighter("python"), get_highlighter("lua")]

        with patch("web.views.get_highlighter", side_effect=AssertionError):
            result = concepts_data("bool", "Boolean", entries, lexers=lexers)

        self.assertIn("True", result["data"][0]["code"])

    def test_unimplemented_concept_is_logged_as_missing(self):
        with patch("web.views.store_missing_info") as mocked:
            concepts_data("bool", "Boolean", self.entries(), visit=object())

        mocked.assert_called_once()
        item_type, item_value, language_context = mocked.call_args[0][1:]
        self.assertEqual((item_type, item_value, language_context),
                         ("concept", "bool", "lua"))

    def test_nothing_is_logged_without_a_visit(self):
        with patch("web.views.store_missing_info") as mocked:
            concepts_data("bool", "Boolean", self.entries())

        mocked.assert_not_called()

    def test_implemented_concept_is_not_logged_as_missing(self):
        """only the lua entry is missing this concept, so only it is recorded"""
        entries = [entry_with({"bool": {"code": "True"}}, "python", "Python")]

        with patch("web.views.store_missing_info") as mocked:
            concepts_data("bool", "Boolean", entries, visit=object())

        mocked.assert_not_called()


class PairLanguagesWithConceptsTests(SimpleTestCase):
    """`pair_languages_with_concepts` labels each cell for the stacked mobile view."""

    def languages(self):
        return [
            {"key": "python", "name": "Python", "version": "3"},
            {"key": "lua", "name": "Lua", "version": "5"},
        ]

    def categories(self, cell_count=2):
        return [{
            "key": "types",
            "concepts": [
                {"key": "bool", "name": "Boolean", "data": [{} for _ in range(cell_count)]},
                {"key": "int", "name": "Integer", "data": [{} for _ in range(cell_count)]},
            ],
        }]

    def test_each_cell_receives_its_own_language(self):
        languages = self.languages()
        categories = self.categories()

        pair_languages_with_concepts(languages, categories)

        for concept in categories[0]["concepts"]:
            self.assertIs(concept["data"][0]["language"], languages[0])
            self.assertIs(concept["data"][1]["language"], languages[1])

    def test_single_entry_reference_is_paired(self):
        languages = self.languages()[:1]
        categories = self.categories(cell_count=1)

        pair_languages_with_concepts(languages, categories)

        self.assertIs(
            categories[0]["concepts"][0]["data"][0]["language"], languages[0])

    def test_every_category_is_paired(self):
        categories = self.categories()
        categories.append({
            "key": "control",
            "concepts": [{"key": "if", "name": "If", "data": [{}, {}]}],
        })

        pair_languages_with_concepts(self.languages(), categories)

        self.assertIn("language", categories[1]["concepts"][0]["data"][0])

    def test_categories_without_concepts_are_tolerated(self):
        categories = [{"key": "empty", "concepts": []}]

        pair_languages_with_concepts(self.languages(), categories)

        self.assertEqual(categories[0]["concepts"], [])

    def test_fewer_cells_than_languages_leaves_the_rest_unpaired(self):
        """a mismatched cell count must not raise or bleed a label across cells"""
        languages = self.languages()
        categories = self.categories(cell_count=1)

        pair_languages_with_concepts(languages, categories)

        self.assertIs(
            categories[0]["concepts"][0]["data"][0]["language"], languages[0])


class StoreUrlInfoTests(TestCase):
    """`store_url_info` must never take a page down when the analytics write fails."""

    def setUp(self):
        self.factory = RequestFactory()

    def test_visit_is_created_from_the_request(self):
        request = self.factory.get(
            "/compare/", HTTP_USER_AGENT="pytest", HTTP_REFERER="https://example.com")

        visit = store_url_info(request)

        self.assertIsNotNone(visit)
        self.assertEqual(visit.url, "/compare/")
        self.assertEqual(visit.user_agent, "pytest")
        self.assertEqual(visit.referer, "https://example.com")
        self.assertEqual(SiteVisit.objects.count(), 1)

    def test_query_string_is_kept_in_the_stored_url(self):
        """the query string is the only record of what was actually looked up"""
        request = self.factory.get("/?concept=data_types&entry=python;3")

        visit = store_url_info(request)

        self.assertIn("concept=data_types", visit.url)
        self.assertIn("entry=python;3", visit.url)

    def test_missing_headers_become_empty_strings(self):
        """the fields are NOT NULL, so absent headers must not raise"""
        visit = store_url_info(self.factory.get("/"))

        self.assertEqual(visit.user_agent, "")
        self.assertEqual(visit.referer, "")

    def test_failed_save_returns_none_instead_of_raising(self):
        """analytics are best-effort; the page must still render"""
        request = self.factory.get("/")

        with patch("web.views.SiteVisit.save", side_effect=OperationalError("down")):
            with self.assertLogs(level="ERROR") as logs:
                self.assertIsNone(store_url_info(request))

        self.assertTrue(
            any("Failed to store URL info" in message for message in logs.output))


class StoreLookupInfoTests(TestCase):
    """`store_lookup_info` records a comparison or reference lookup."""

    def setUp(self):
        self.factory = RequestFactory()
        self.visit = store_url_info(self.factory.get("/"))

    def test_lookup_is_linked_to_its_visit(self):
        store_lookup_info(None, self.visit, "python", "3", "java", "17", "data_types")

        lookup = LookupData.objects.get()
        self.assertEqual(
            (lookup.entry1, lookup.version1, lookup.entry2, lookup.version2,
             lookup.structure),
            ("python", "3", "java", "17", "data_types"))
        self.assertEqual(lookup.site_visit, self.visit)

    def test_reference_lookup_stores_empty_second_entry(self):
        store_lookup_info(None, self.visit, "python", "3", "", "", "data_types")

        lookup = LookupData.objects.get()
        self.assertEqual((lookup.entry2, lookup.version2), ("", ""))

    def test_lookup_nothing_is_written_without_a_visit(self):
        store_lookup_info(None, None, "python", "3", "java", "17", "data_types")

        self.assertEqual(LookupData.objects.count(), 0)

    def test_lookup_failed_save_is_swallowed_and_logged(self):
        """the analytics write is best-effort, but it must not fail silently"""
        with patch("web.views.LookupData.save", side_effect=OperationalError("down")):
            with self.assertLogs(level="ERROR") as logs:
                store_lookup_info(
                    None, self.visit, "python", "3", "java", "17", "data_types")

        self.assertEqual(LookupData.objects.count(), 0)
        self.assertTrue(
            any("Failed to store lookup info" in message for message in logs.output))


class StoreMissingInfoTests(TestCase):
    """`store_missing_info` records gaps so maintainers can see what to add."""

    def setUp(self):
        self.factory = RequestFactory()
        self.visit = store_url_info(self.factory.get("/"))

    def test_missing_item_is_recorded(self):
        store_missing_info(self.visit, "language", "cobol")

        missing = MissingLookup.objects.get()
        self.assertEqual(missing.item_type, "language")
        self.assertEqual(missing.item_value, "cobol")
        self.assertIsNone(missing.language_context)
        self.assertEqual(missing.site_visit, self.visit)

    def test_language_context_is_kept_when_given(self):
        store_missing_info(self.visit, "concept", "tuple", "python")

        missing = MissingLookup.objects.get()
        self.assertEqual(missing.language_context, "python")

    def test_missing_nothing_is_written_without_a_visit(self):
        store_missing_info(None, "language", "cobol")

        self.assertEqual(MissingLookup.objects.count(), 0)

    def test_missing_failed_save_is_swallowed_and_logged(self):
        """the analytics write is best-effort, but it must not fail silently"""
        with patch("web.views.MissingLookup.save", side_effect=OperationalError("down")):
            with self.assertLogs(level="ERROR") as logs:
                store_missing_info(self.visit, "language", "cobol")

        self.assertEqual(MissingLookup.objects.count(), 0)
        self.assertTrue(
            any("Failed to store missing info" in message for message in logs.output))