"""codethesaur.us views"""
import json
import logging
import os
import re

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.http import (
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotFound,
    HttpResponseServerError,
)
from django.shortcuts import HttpResponse, render
from django.utils.html import escape, strip_tags
from django.views.decorators.http import require_http_methods
from pygments import highlight
from pygments.formatters.html import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

from codethesaurus.settings import BASE_DIR
from web.models import (
    LookupData,
    MissingEntryError,
    MissingLookup,
    MissingStructureError,
    SiteVisit,
    ThesaurusEntry,
    ThesaurusMetaInfo,
)
from web.thesaurus_template_generators import generate_entry_template


def _sanitize_query_param(value):
    if value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    # Remove control characters and limit length
    value = re.sub(r"[\x00-\x1f\x7f]", " ", value)
    value = value[:200]
    return value.strip()


def _sanitized_param(value):
    """Sanitize a URL or query value for storage and for filesystem use.

    Never falls back to the unsanitized value: `_sanitize_query_param` returns
    "" for a string made entirely of control characters, so the old
    `_sanitize_query_param(x) or x` idiom handed the raw control characters
    straight back -- including a null byte, which makes `os.scandir` raise.

    :param value: the value to sanitize
    :return: the sanitized value, or "" if nothing survived
    """
    return _sanitize_query_param(value) or ""


def store_url_info(request):
    try:
        if 'HTTP_USER_AGENT' in request.META:
            user_agent = request.META['HTTP_USER_AGENT']
        else:
            user_agent = ""

        if 'HTTP_REFERER' in request.META:
            referer = request.META['HTTP_REFERER']
        else:
            referer = ""

        visit = SiteVisit(
            url=request.get_full_path(),
            user_agent=user_agent,
            referer=referer,
        )
        with transaction.atomic():
            visit.save()
        return visit
    except Exception as e:
        logging.error("Failed to store URL info: %s", _sanitize_query_param(str(e)))
        return None


def store_lookup_info(request, visit, entry1, version1, entry2, version2, structure):
    if not visit:
        return
    try:
        info = LookupData(
            entry1=entry1,
            version1=version1,
            entry2=entry2,
            version2=version2,
            structure=structure,
            site_visit=visit
        )
        with transaction.atomic():
            info.save()
    except Exception as e:
        logging.error("Failed to store lookup info: %s", _sanitize_query_param(str(e)))


def store_missing_info(visit, item_type, item_value, language_context=None):
    if not visit:
        return
    try:
        info = MissingLookup(
            item_type=item_type,
            item_value=item_value,
            language_context=language_context,
            site_visit=visit
        )
        with transaction.atomic():
            info.save()
    except Exception as e:
        logging.error("Failed to store missing info: %s", _sanitize_query_param(str(e)))


@require_http_methods(['GET'])
def index(request):
    """
    Renders the home page (/)

    :param request: HttpRequest object
    :return: HttpResponse object with rendered object of the page
    """

    store_url_info(request)
    if "entry" in request.GET and "concept" in request.GET:
        return concepts(request)

    meta_info = ThesaurusMetaInfo()
    thesauruses_dir = os.path.join(BASE_DIR, 'web', 'thesauruses')
    meta_dir = os.path.join(thesauruses_dir, '_meta')
    meta_concepts = os.listdir(meta_dir)

    meta_data_entries = dict()
    for key in meta_info.languages:
        entry = meta_info.entry(key)
        # Find which category this entry belongs to
        category_name = "Other"
        for cat_key, cat_label in meta_info.categories.items():
            if os.path.exists(os.path.join(thesauruses_dir, cat_key, key)):
                category_name = cat_label
                break
        
        meta_data_entries[key] = {
            "name": entry.name,
            "category": category_name,
            "versions": [{
                "name": entry.name,
                "version": version,
                "availStructs": []
            } for version in entry.versions()]
        }

    for category in os.listdir(thesauruses_dir):
        category_path = os.path.join(thesauruses_dir, category)
        if category == '_meta' or not os.path.isdir(category_path):
            continue
        for entry_dir in os.listdir(category_path):
            entry_path = os.path.join(category_path, entry_dir)
            if not os.path.isdir(entry_path):
                continue
            for ver in os.listdir(entry_path):
                ver_path = os.path.join(entry_path, ver)
                if not os.path.isdir(ver_path):
                    continue
                for concept_json in meta_concepts:
                    concept_name = concept_json.split('.')[0]
                    if concept_json in os.listdir(ver_path):
                        if entry_dir in meta_data_entries:
                            for i in meta_data_entries[entry_dir]['versions']:
                                if i['version'] == ver:
                                    i['availStructs'].append(concept_name)
                                    break

    # Group meta_data_entries by category for the template
    grouped_entries = []
    for cat_key, cat_label in meta_info.categories.items():
        category_data = {
            "key": cat_key,
            "label": cat_label,
            "entries": {},
            "structures": meta_info.category_structures.get(cat_key, {})
        }
        for key, data in meta_data_entries.items():
            if data['category'] == cat_label:
                category_data["entries"][key] = data['versions']
        
        if category_data["entries"]:
            grouped_entries.append(category_data)

    content = {
        'title': 'Welcome',
        'languages': grouped_entries,
        'structures': meta_info.structures,
        'description': 'Code Thesaurus: A polyglot developer reference tool'
    }
    return render(request, 'index.html', content)


@require_http_methods(['GET'])
def statistics(request):
    """
    Renders the statistics page (/statistics/)

    :param request: HttpRequest object
    :return: HttpResponse object with rendered object of the page
    """
    store_url_info(request)

    meta_info = ThesaurusMetaInfo()

    # Most popular languages (considering both language1 and language2)
    # We need to aggregate counts for each language across both fields.
    # A simple way is to get counts for each and then merge them in Python.
    entry1_counts = LookupData.objects.values('entry1').annotate(count=Count('entry1'))
    entry2_counts = LookupData.objects.exclude(entry2='').values('entry2').annotate(count=Count('entry2'))

    combined_counts = {}
    for item in entry1_counts:
        entry = item['entry1']
        combined_counts[entry] = combined_counts.get(entry, 0) + item['count']
    for item in entry2_counts:
        entry = item['entry2']
        combined_counts[entry] = combined_counts.get(entry, 0) + item['count']

    sorted_langs = sorted(combined_counts.items(), key=lambda x: x[1], reverse=True)
    popular_languages = []
    for lang_key, count in sorted_langs[:10]:
        try:
            name = meta_info.entry_name(lang_key)
        except (KeyError, MissingEntryError):
            name = lang_key
        popular_languages.append({'name': name, 'count': count})

    # Most popular structures
    structure_counts = LookupData.objects.values('structure').annotate(count=Count('structure')).order_by('-count')[:10]
    popular_structures = []
    for item in structure_counts:
        try:
            name = meta_info.structure_name(item['structure'])
        except (KeyError, MissingStructureError):
            name = item['structure']
        popular_structures.append({'name': name, 'count': item['count']})

    # Most popular comparisons
    # Using a technique to ensure (lang1, lang2) is treated the same as (lang2, lang1) if we wanted to,
    # but let's keep it simple and just look at pairs as they are.
    comparison_counts = LookupData.objects.exclude(entry2='').values('entry1', 'entry2').annotate(count=Count('id')).order_by('-count')[:10]
    popular_comparisons = []
    for item in comparison_counts:
        try:
            name1 = meta_info.entry_name(item['entry1'])
        except (KeyError, MissingEntryError):
            name1 = item['entry1']
        try:
            name2 = meta_info.entry_name(item['entry2'])
        except (KeyError, MissingEntryError):
            name2 = item['entry2']
        popular_comparisons.append({'lang1': name1, 'lang2': name2, 'count': item['count']})

    total_visits = SiteVisit.objects.count()
    total_lookups = LookupData.objects.count()

    # Unique language comparisons
    unique_comparisons_count = LookupData.objects.exclude(entry2='').values('entry1', 'entry2').distinct().count()

    # Unique concept categories (structures) looked up
    unique_structures_count = LookupData.objects.values('structure').distinct().count()

    # Most popular concept-language pairs (e.g., Javascript functions)
    concept_lang_counts = {}
    for entry in LookupData.objects.all():
        # Count for language 1
        key1 = (entry.entry1, entry.structure)
        concept_lang_counts[key1] = concept_lang_counts[key1] + 1 if key1 in concept_lang_counts else 1
        # Count for language 2 if it exists
        if entry.entry2:
            key2 = (entry.entry2, entry.structure)
            concept_lang_counts[key2] = concept_lang_counts[key2] + 1 if key2 in concept_lang_counts else 1
    
    sorted_concept_langs = sorted(concept_lang_counts.items(), key=lambda x: x[1], reverse=True)
    popular_concept_langs = []
    for (lang_key, struct_key), count in sorted_concept_langs[:10]:
        try:
            lang_name = meta_info.entry_name(lang_key)
        except (KeyError, MissingEntryError):
            lang_name = lang_key
        try:
            struct_name = meta_info.structure_name(struct_key)
        except (KeyError, MissingStructureError):
            struct_name = struct_key
        popular_concept_langs.append({
            'label': f"{lang_name} {struct_name}",
            'lang': lang_name,
            'struct': struct_name,
            'count': count
        })

    # Recent lookups
    recent_lookups_query = LookupData.objects.order_by('-date_time')[:10]
    recent_lookups = []
    for item in recent_lookups_query:
        try:
            name1 = meta_info.entry_name(item.entry1)
        except (KeyError, MissingEntryError):
            name1 = item.entry1
        try:
            name2 = meta_info.entry_name(item.entry2) if item.entry2 else None
        except (KeyError, MissingEntryError):
            name2 = item.entry2
        
        try:
            struct_name = meta_info.structure_name(item.structure)
        except (KeyError, MissingStructureError):
            struct_name = item.structure

        recent_lookups.append({
            'lang1': name1,
            'lang2': name2,
            'structure': struct_name,
            'date_time': item.date_time
        })

    # Missing items statistics
    missing_items_counts = MissingLookup.objects.values('item_type', 'item_value', 'language_context') \
        .annotate(count=Count('id')).order_by('-count')[:15]
    
    missing_items = []
    for item in missing_items_counts:
        label = item['item_value']
        if item['item_type'] == 'language':
            label = f"ThesaurusEntry: {item['item_value']}"
        elif item['item_type'] == 'structure':
            try:
                lang_name = meta_info.entry_name(item['language_context'])
            except (KeyError, MissingEntryError):
                lang_name = item['language_context']
            label = f"Structure: {item['item_value']} (for {lang_name})"
        elif item['item_type'] == 'concept':
            try:
                lang_name = meta_info.entry_name(item['language_context'])
            except (KeyError, MissingEntryError):
                lang_name = item['language_context']
            label = f"Concept: {item['item_value']} (missing in {lang_name})"
        
        missing_items.append({
            'label': label,
            'count': item['count'],
            'type': item['item_type']
        })

    context = {
        'title': 'Statistics',
        'popular_languages': popular_languages,
        'popular_structures': popular_structures,
        'popular_comparisons': popular_comparisons,
        'popular_concept_langs': popular_concept_langs,
        'recent_lookups': recent_lookups,
        'missing_items': missing_items,
        'total_visits': total_visits,
        'total_lookups': total_lookups,
        'unique_comparisons_count': unique_comparisons_count,
        'unique_structures_count': unique_structures_count,
        'popular_languages_json': json.dumps(popular_languages),
        'popular_structures_json': json.dumps(popular_structures),
        'popular_concept_langs_json': json.dumps(popular_concept_langs),
    }

    return render(request, 'statistics.html', context)


@require_http_methods(['GET'])
def about(request):
    """
    Renders the about page (/about)

    :param request: HttpRequest object
    :return: HttpResponse object with rendered object of the page
    """
    store_url_info(request)

    content = {
        'title': 'About',
        'description': 'Code Thesaurus: A polyglot developer reference tool'
    }
    return render(request, 'about.html', content)


@require_http_methods(['GET'])
def concepts(request):
    """
    Renders the page comparing two language structures (/compare)

    :param request: HttpRequest object
    :return: HttpResponse object with rendered object of the page
    """
    visit = store_url_info(request)

    entry_strings, structure_key, errors = clean_concepts_parameters(request.GET)
    if errors:
        return render_errors(request, errors)

    meta_info = ThesaurusMetaInfo()
    try:
        meta_structure = meta_info.structure(structure_key)
    except KeyError:
        return render_errors(request, ["The structure/concept isn't valid. Double-check your URL and try again."])

    try:
        entries = meta_info.load_entries(entry_strings, meta_structure)
    except MissingStructureError as missing_structure:
        store_missing_info(
            visit,
            'structure',
            missing_structure.structure.key,
            missing_structure.entry_key
        )
        return HttpResponseNotFound(render(
            request,
            "error_missing_structure.html",
            {
                "key": missing_structure.structure.key,
                "name": missing_structure.structure.name,
                "entry": missing_structure.entry_key,
                "entry_name": missing_structure.entry_name,
                "version": missing_structure.entry_version,
                "template": generate_entry_template(
                    missing_structure.entry_key,
                    missing_structure.structure.key,
                    missing_structure.entry_version
                )
            }
        ))
    except MissingEntryError as missing_entry:
        store_missing_info(visit, 'language', missing_entry.key)
        errors.append(f"The entry \"{missing_entry.key}\" isn't valid. Double-check your URL and try again.")

    if errors:
        return render_errors(request, errors)

    if _has_identical_entries(entries):
        return render_errors(
            request,
            ["Cannot compare identical language and version combinations. Please select different languages or versions."],
        )

    store_lookup_info(
        request,
        visit,
        entries[0].key,
        entries[0].version,
        entries[1].key if len(entries) > 1 else "",
        entries[1].version if len(entries) > 1 else "",
        meta_structure.key
    )

    lexers = [get_highlighter(entry.key) for entry in entries]
    all_categories = []

    for (category_key, category) in meta_structure.categories.items():
        concept_keys = list(category.keys())
        concepts_list = [concepts_data(key, name, entries, lexers, visit) for (key, name) in category.items()]

        category_entry = {
            "key": category_key,
            "concepts": concepts_list,
            "is_incomplete": []
        }

        for entry in entries:
            is_incomplete = False
            # If nothing in this category is implemented for this language
            if not entry.has_any_implemented_in_category(concept_keys):
                is_incomplete = True
            # OR if at least one concept is missing code/comment
            elif entry.is_category_incomplete(concept_keys):
                is_incomplete = True
            
            category_entry["is_incomplete"].append(is_incomplete)
            
        all_categories.append(category_entry)

    for i, entry in enumerate(entries):
        entry._is_incomplete = any(cat["is_incomplete"][i] for cat in all_categories)

    return render_concepts(request, entries, meta_structure, all_categories)


@require_http_methods(['GET'])
def render_concepts(request, entries, structure, all_categories):
    """Renders the `structure` page for all `entries`"""

    entry_name_versions = [f"{l.name} (version {l.version})" for l in entries]
    if len(entries) == 1:
        title = f"Reference for {entry_name_versions[0]}"
    else:
        title = f"Comparing {', '.join(entry_name_versions[:-1])} and {entry_name_versions[-1]}"

    languages = [
        {
            "key": entry.key,
            "version": entry.version,
            "name": entry.name,
            "is_incomplete": entry._is_incomplete,
        }
        for entry in entries
    ]
    pair_languages_with_concepts(languages, all_categories)

    response = {
        "title": title,
        "concept": structure.key,
        "concept_name": structure.name,
        "languages": languages,
        "categories": all_categories,
        "description": f"Code Thesaurus: {title}"
    }

    return render(request, 'concepts.html', response)


def pair_languages_with_concepts(languages, all_categories):
    """
    Attaches the matching language to every per-entry concept cell.

    `concepts_data` builds one cell per entry in the order they were requested, but
    knows nothing about the friendly language names the template renders. Pairing
    them here lets a cell label itself, which matters on narrow screens where the
    cards stack and the column header no longer sits above them.

    :param languages: list of language dicts, in entry order
    :param all_categories: category/concept structure, mutated in place
    """
    for category in all_categories:
        for concept in category["concepts"]:
            for index, data in enumerate(concept["data"]):
                data["language"] = languages[index]


def error_handler_400_bad_request(request, exception):
    """
    Renders the page for a generic client error (HTTP 400)

    :param request: HttpRequest object
    :param exception: details about the exception
    :return: HttpResponse object with rendered object of the page
    """
    store_url_info(request)

    logging.error(exception)
    response = render(request, 'error400.html')
    return HttpResponseBadRequest(response)


def error_handler_403_forbidden(request, exception):
    """
    Renders the page for a forbidden error (HTTP 403)

    :param request: HttpRequest object
    :param exception: details about the exception
    :return: HttpResponse object with rendered object of the page
    """
    store_url_info(request)

    logging.error(exception)
    response = render(request, 'error403.html')
    return HttpResponseForbidden(response)


def error_handler_404_not_found(request, exception):
    """
    Renders the page for a file not found error (HTTP 404)

    :param request: HttpRequest object
    :param exception: details about the exception
    :return: HttpResponse object with rendered object of the page
    """
    store_url_info(request)

    logging.info(request)
    response = render(request, 'error404.html')
    return HttpResponseNotFound(response)


def error_handler_500_server_error(request):
    """
    Renders the page for a generic server error (HTTP 500)

    :param request: HttpRequest object
    :return: HttpResponse object with rendered object of the page
    """
    try:
        store_url_info(request)
    except Exception:
        pass

    logging.error(f"500 error at {request.get_full_path()}")
    response = render(request, 'error500.html')
    return HttpResponseServerError(response)

#get lexer 
def get_highlighter(entry_key):
    SIMILAR_LEXERS = settings.SIMILAR_LEXERS
    try:
        lexer = get_lexer_by_name(entry_key, startinline=True)
    except ClassNotFound:
        lexer = get_lexer_by_name(SIMILAR_LEXERS.get(entry_key, "text"), startinline=True)
    return lexer

# Helper functions
def format_code_for_display(concept_key, entry, lexer=None):
    """
    Returns the formatted HTML formatted syntax-highlighted text for a concept key (from a meta
            thesaurus file) and an entry

    Returns None (rather than placeholder text) when there is no code to show, so
    that the template can render an appropriate placeholder instead of presenting
    a bare string as though it were a syntax-highlighted example. Note that
    `concept_code` reports an empty string for a not-implemented concept, so this
    also covers those, and `concept_implemented` never needs re-checking here.

    :param concept_key: name of the key to format
    :param entry: entry to format it (in meta entry/syntax highlighter format)
    :param lexer: optional pre-fetched lexer
    :return: string with code with applied HTML formatting, or None
    """

    if entry.concept_unknown(concept_key) or not entry.concept_code(concept_key):
        return None
    if lexer is None:
        lexer = get_highlighter(entry.key)
    return highlight(
        entry.concept_code(concept_key),
        lexer,
        HtmlFormatter()
    )


def format_placeholder_for_display(concept_key, entry):
    """
    Returns the placeholder text to show when a concept has neither code nor a comment.

    Returning None keeps the comparison cell empty-free: every cell either shows
    code, a note, or an explicit placeholder explaining why there is nothing.

    :param concept_key: the concept key located in the meta thesaurus JSON file
    :param entry: the entry to fetch concept key from
    :return: placeholder text, or None when the concept has real content
    """
    if entry.concept_unknown(concept_key):
        return "No entry for this concept yet"
    if not entry.concept_implemented(concept_key):
        return "Not implemented in this language"
    if not entry.concept_code(concept_key) and not entry.concept_comment(concept_key):
        return "No example yet"
    return None


def concepts_data(key, name, entries, lexers=None, visit=None):
    """
    Generates the comparison object of a single concept

    :param key: key of the concept
    :param name: name of the concept
    :param entries: list of entries to compare / get a reference for
    :param lexers: optional list of pre-fetched lexers corresponding to entries
    :param visit: optional SiteVisit for logging missing items
    :return: dict with code, comment and placeholder for each entry
    """
    data = []
    for i, entry in enumerate(entries):
        lexer = lexers[i] if lexers else None
        
        # Log if concept is not implemented
        if visit and not entry.concept_implemented(key):
            store_missing_info(visit, 'concept', key, entry.key)
            
        data.append({
            "code": format_code_for_display(key, entry, lexer),
            "comment": entry.concept_comment(key),
            "placeholder": format_placeholder_for_display(key, entry)
        })

    return {
        "key": key,
        "name": name,
        "data": data,
    }


def _has_identical_entries(entries):
    """Return True if two or more entries share the same language key and version."""
    seen = set()
    for entry in entries:
        entry_id = (entry.key, entry.version)
        if entry_id in seen:
            return True
        seen.add(entry_id)
    return False


def render_errors(request, errors):
    """Render a list of errors with errormisc template"""
    error_page_data = {
        "errors": errors
    }
    response = render(request, 'errormisc.html', error_page_data)

    return HttpResponseNotFound(response)


def clean_concepts_parameters(parameters):
    """Verify and clean up the parameters for concepts view"""

    entry_strings = list(parameters.getlist('entry'))
    # legacy parameter names
    if "lang" in parameters:
        entry_strings.append(parameters['lang'])
    if "lang1" in parameters:
        entry_strings.append(parameters['lang1'])
    if "lang2" in parameters:
        entry_strings.append(parameters['lang2'])

    entry_keys_versions = []
    for entry_str in entry_strings:
        # Split on the separator *before* escaping: `escape()` rewrites `&` as
        # `&amp;`, and that entity contains the very `;` that separates the key
        # from the version, so escaping first truncates the key and promotes
        # the rest of the entity to the version.
        key, separator, version = strip_tags(entry_str).partition(";")
        entry_keys_versions.append((escape(key), escape(version) if separator else None))
    structure_key = escape(strip_tags(parameters.get('concept', '')))

    errors = []
    if not structure_key:
        errors.append("The URL didn't specify a structure/concept to look up.")
    if not entry_keys_versions:
        errors.append("The URL didn't specify any entries to look up.")
    return entry_keys_versions, structure_key, errors


# API functions

def api_reference(request, structure_key, lang, version):
    """
    Returns the filled template for a given language and concept

    :param request: HttpRequest object
    :param structure_key: concept
    :param lang: language
    :param version: version
    :return: HttpResponse filled template of concept
    """
    visit = store_url_info(request)

    # Sanitize before the values reach ThesaurusEntry: it builds filesystem
    # paths from them, and a raw control character there raises out of
    # os.scandir instead of producing a not-found response.
    entry_obj = ThesaurusEntry(_sanitized_param(lang), "")

    try:
        response = entry_obj.load_filled_concepts(
            _sanitized_param(structure_key), _sanitized_param(version))
    except Exception as e:
        # Determine if it's a language or structure issue
        # If ThesaurusEntry(lang, "") failed to find versions, it might be a language issue
        if not entry_obj.versions():
            store_missing_info(visit, 'language', _sanitize_query_param(lang))
        else:
            store_missing_info(visit, 'structure', _sanitize_query_param(structure_key), _sanitize_query_param(lang))
        return error_handler_404_not_found(request, e)

    store_lookup_info(
        request,
        visit,
        _sanitized_param(lang),
        _sanitized_param(version),
        "",
        "",
        _sanitized_param(structure_key)
    )

    return HttpResponse(response, content_type="application/json")

def api_compare(request, structure_key, lang1, version1, lang2, version2):
    """
    Returns the comparison between two languages for a given structure

    :param request: HttpRequest object
    :param structure_key: concept
    :param lang1: language 1
    :param version1: version 1
    :param lang2: language 2
    :param version2: version 2
    :return: HttpResponse response
    """
    visit = store_url_info(request)

    clean_structure_key = _sanitized_param(structure_key)
    clean_lang1 = _sanitized_param(lang1)
    clean_version1 = _sanitized_param(version1)
    clean_lang2 = _sanitized_param(lang2)
    clean_version2 = _sanitized_param(version2)

    if clean_lang1 == clean_lang2 and clean_version1 == clean_version2:
        return HttpResponseBadRequest(
            json.dumps({"error": "Cannot compare identical language and version combinations."}),
            content_type="application/json",
        )

    try:
        response = ThesaurusEntry(clean_lang1, "").load_comparison(
            clean_structure_key,
            clean_lang2,
            clean_version2,
            clean_version1
        )
    except Exception:
        # Simple logging for now
        store_missing_info(
            visit,
            'structure',
            clean_structure_key,
            _sanitized_param(f"{lang1}/{lang2}")
        )
        return HttpResponseNotFound()

    store_lookup_info(
        request,
        visit,
        clean_lang1,
        clean_version1,
        clean_lang2,
        clean_version2,
        clean_structure_key
    )

    return HttpResponse(response, content_type="application/json")
