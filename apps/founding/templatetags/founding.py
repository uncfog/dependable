from django import template

from ..places import button

register = template.Library()


@register.inclusion_tag("founding/_button.html")
def founding_button(css_class="sc-pill sc-pill-glass"):
    """The "Join the Pioneers" button, with the places line under it."""
    return {"button": button(), "css_class": css_class}


@register.simple_tag
def founding_places():
    """The button's text and line, for pages that lay them out themselves."""
    return button()
