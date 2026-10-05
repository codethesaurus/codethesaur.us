"""Tests for the custom error handlers wired up in codethesaurus/urls.py."""
from unittest.mock import patch

from django.db.utils import OperationalError
from django.test import TestCase, override_settings
from django.test.client import RequestFactory
from django.urls import get_resolver

from web.models import SiteVisit
from web.views import (
    error_handler_400_bad_request,
    error_handler_403_forbidden,
    error_handler_404_not_found,
    error_handler_500_server_error,
)


@override_settings(ROOT_URLCONF='web.tests.error_urls')
class RaisedExceptionTests(TestCase):
    """Each status must reach its handler through Django's own exception mapping."""

    def test_suspicious_operation_renders_the_400_page(self):
        response = self.client.get('/bad/')

        self.assertEqual(response.status_code, 400)
        self.assertTemplateUsed(response, 'error400.html')

    def test_permission_denied_renders_the_403_page(self):
        response = self.client.get('/forbidden/')

        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, 'error403.html')

    def test_http404_renders_the_404_page(self):
        response = self.client.get('/missing/')

        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, 'error404.html')

    @override_settings(DEBUG=False)
    def test_unhandled_exception_renders_the_500_page(self):
        """`handler500` is only consulted when DEBUG is off"""
        self.client.raise_request_exception = False

        response = self.client.get('/boom/')

        self.assertEqual(response.status_code, 500)
        self.assertTemplateUsed(response, 'error500.html')


class ErrorHandlerTests(TestCase):
    """The handlers called directly: status codes, page content and analytics."""

    def setUp(self):
        self.factory = RequestFactory()

    def call_handler(self, handler, url, *args):
        """Invoke a handler with the request/error it logs captured.

        Each handler logs the request on the way out -- 400/403/500 at ERROR
        level, 404 at INFO -- so capturing at INFO keeps the test report
        readable without failing whichever level a handler happens to use.
        """
        with self.assertLogs(level="INFO"):
            return handler(self.factory.get(url), *args)

    def assert_records_visit(self, response, expected_status, expected_text):
        self.assertEqual(response.status_code, expected_status)
        self.assertContains(response, expected_text, status_code=expected_status)
        self.assertEqual(SiteVisit.objects.count(), 1)

    def test_400_handler(self):
        response = self.call_handler(
            error_handler_400_bad_request, '/bad/', Exception('bad'))

        self.assert_records_visit(response, 400, '400 Error - Bad Request!')

    def test_403_handler(self):
        response = self.call_handler(
            error_handler_403_forbidden, '/forbidden/', Exception('no'))

        self.assert_records_visit(response, 403, '403 Error - Forbidden!')

    def test_404_handler(self):
        response = self.call_handler(
            error_handler_404_not_found, '/missing/', Exception('gone'))

        self.assert_records_visit(response, 404, '404 Error - Not Found!')

    def test_500_handler(self):
        response = self.call_handler(error_handler_500_server_error, '/boom/')

        self.assert_records_visit(response, 500, 'We’ll be back soon!')

    def test_500_handler_survives_a_failing_analytics_write(self):
        """rendering the apology page matters more than recording the visit"""
        with patch('web.views.store_url_info', side_effect=OperationalError('down')):
            with self.assertLogs(level="ERROR"):
                response = error_handler_500_server_error(self.factory.get('/boom/'))

        self.assertEqual(response.status_code, 500)
        self.assertContains(response, 'We’ll be back soon!', status_code=500)
        self.assertEqual(SiteVisit.objects.count(), 0)

    def test_every_handler_renders_the_shared_shell(self):
        """an error page should still look like part of the site"""
        handlers = [
            (error_handler_400_bad_request, Exception('bad'), 400),
            (error_handler_403_forbidden, Exception('no'), 403),
            (error_handler_404_not_found, Exception('gone'), 404),
            (error_handler_500_server_error, None, 500),
        ]

        for handler, exception, status in handlers:
            with self.subTest(status=status):
                args = () if exception is None else (exception,)
                response = self.call_handler(handler, '/boom/', *args)

                self.assertEqual(response.status_code, status)
                self.assertContains(response, '<nav', status_code=status)


class ErrorHandlerWiringTests(TestCase):
    """Every status must still be pointed at a real handler in production."""

    def test_all_four_handlers_resolve(self):
        resolver = get_resolver()
        expected = {
            400: error_handler_400_bad_request,
            403: error_handler_403_forbidden,
            404: error_handler_404_not_found,
            500: error_handler_500_server_error,
        }

        for code, handler in expected.items():
            with self.subTest(code=code):
                self.assertEqual(resolver.resolve_error_handler(code), handler)

    def test_admin_login_still_redirects(self):
        """the error wiring must not shadow the admin login redirect"""
        response = self.client.get('/admin/')

        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response.headers['Location'])
