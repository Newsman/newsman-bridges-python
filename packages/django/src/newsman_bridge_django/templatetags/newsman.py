"""Template tags: ``{% load newsman %}``."""

from __future__ import annotations

from typing import Any

from django import template
from django.utils.safestring import SafeString, mark_safe
from newsman.tracking import TrackingScript

from ..conf import get_setting
from ..tracking import csp_nonce, tracking_script

register = template.Library()


@register.simple_tag(takes_context=True)
def newsman_tracking(context: dict[str, Any], script: object = None) -> SafeString:
    """Prints the NewsMAN Remarketing script; put it before ``</body>``.

        {% load newsman %}
        {% newsman_tracking %}             {# the loader and the page view #}
        {% newsman_tracking my_script %}   {# a script the view prepared, with its events #}

    Prints nothing when the project has no ``NEWSMAN["REMARKETING_ID"]`` and no script is given.
    """
    request = context.get("request")
    if script is None or script == "":
        if not get_setting("REMARKETING_ID"):
            return mark_safe("")
        script = tracking_script(request)
    elif not isinstance(script, TrackingScript):
        raise template.TemplateSyntaxError(
            "newsman_tracking takes a newsman.tracking.TrackingScript, or nothing."
        )
    elif request is not None:
        nonce = csp_nonce(request)
        if nonce:
            script.nonce(nonce)

    # The script encodes every value it prints for use inside a script element.
    return mark_safe(script.render())  # noqa: S308
