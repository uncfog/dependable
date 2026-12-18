from django import template

from ..places import button

register = template.Library()


@register.inclusion_tag("founding/_button.html")
def founding_button(css_class="sc-pill sc-pill-glass", line_class="sc-legal"):
    """The "Join the Founding School Cohort" button, with the places line under it.

    The defaults suit the navy splash; pale pages pass their own classes.
    """
    return {"button": button(), "css_class": css_class, "line_class": line_class}


@register.simple_tag
def founding_places():
    """The button's text and line, for pages that lay them out themselves."""
    return button()
