import logging

from django.conf import settings
from django.core import mail
from django.test import TestCase, override_settings

from codethesaurus.settings import parse_admins

request_logger = logging.getLogger("django.request")


class ParseAdminsTests(TestCase):
    """`ADMINS` is a `Name:email,...` environment string.

    A malformed value must not stop the site booting, so every shape of bad
    input has to be skipped rather than allowed to raise.
    """

    def test_empty_string_gives_no_admins(self):
        self.assertEqual(parse_admins(""), [])

    def test_single_admin_is_parsed(self):
        self.assertEqual(parse_admins("Sarah:sarah@example.com"),
                         ["sarah@example.com"])

    def test_several_admins_are_parsed(self):
        parsed = parse_admins("Sarah:sarah@example.com,Jo:jo@example.com")

        self.assertEqual(parsed, ["sarah@example.com", "jo@example.com"])

    def test_entry_without_a_colon_is_skipped(self):
        """this used to raise IndexError and take the whole site down"""
        self.assertEqual(parse_admins("broken-no-colon"), [])

    def test_entry_without_an_email_is_skipped(self):
        self.assertEqual(parse_admins("NoEmail:"), [])

    def test_bad_entries_do_not_lose_the_good_ones(self):
        parsed = parse_admins("broken,Sarah:sarah@example.com,also-broken")

        self.assertEqual(parsed, ["sarah@example.com"])

    def test_surrounding_whitespace_is_trimmed(self):
        self.assertEqual(parse_admins(" Sarah : sarah@example.com "),
                         ["sarah@example.com"])

    def test_a_colon_inside_the_name_does_not_break_the_address(self):
        """partition() splits on the first colon only"""
        self.assertEqual(parse_admins("A:B:sarah@example.com"),
                         ["B:sarah@example.com"])


class EmailSettingsTests(TestCase):
    def test_uses_mailers_instead_of_deprecated_email_settings(self):
        self.assertTrue(hasattr(settings, "MAILERS"))
        for deprecated in (
            "EMAIL_HOST",
            "EMAIL_HOST_USER",
            "EMAIL_HOST_PASSWORD",
            "EMAIL_PORT",
            "EMAIL_USE_SSL",
            "EMAIL_USE_TLS",
        ):
            self.assertFalse(
                hasattr(settings, deprecated),
                f"{deprecated} requested removal: use MAILERS instead",
            )

    def test_mail_admins_handler_is_attached_to_django_logger(self):
        handlers = logging.getLogger("django").handlers
        admin_handlers = [
            handler
            for handler in handlers
            if handler.__class__.__name__ == "AdminEmailHandler"
        ]
        self.assertTrue(admin_handlers, "AdminEmailHandler not wired to django logger")
        self.assertTrue(
            all(getattr(handler, "include_html", False) for handler in admin_handlers),
            "mail_admins handler must include HTML (was dead config)",
        )

    @override_settings(DEBUG=False, ADMINS=["admin@example.com"])
    def test_error_log_email_sent_to_admins_with_html(self):
        try:
            raise ValueError("test error")
        except ValueError:
            request_logger.exception("Test error for admin email")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertTrue(message.alternatives, "expected HTML alternative in error email")