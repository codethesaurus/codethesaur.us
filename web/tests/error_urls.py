"""URLconf whose views raise, so the custom error handlers can be reached for real.

Django only invokes a `handler400`/`403`/`404`/`500` when an exception actually
propagates out of a view, so the handler tests need views that raise.
"""

from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.http import Http404
from django.urls import path


def bad_request(request):
    """`SuspiciousOperation` is what Django maps onto a 400."""
    raise SuspiciousOperation("malformed request")


def forbidden(request):
    """`PermissionDenied` is what Django maps onto a 403."""
    raise PermissionDenied("no entry")


def not_found(request):
    """`Http404` is what Django maps onto a 404."""
    raise Http404("no such page")


def server_error(request):
    """Anything unhandled becomes a 500."""
    raise ValueError("boom")


urlpatterns = [
    path('bad/', bad_request),
    path('forbidden/', forbidden),
    path('missing/', not_found),
    path('boom/', server_error),
]

# Mirrors codethesaurus/urls.py; the real wiring is asserted separately in
# test_error_handlers.py so a handler dropped from production is still caught.
# Django reads these exact lowercase names off the module, so invalid-name does not apply.
# pylint: disable=invalid-name
handler400 = 'web.views.error_handler_400_bad_request'
handler403 = 'web.views.error_handler_403_forbidden'
handler404 = 'web.views.error_handler_404_not_found'
handler500 = 'web.views.error_handler_500_server_error'
