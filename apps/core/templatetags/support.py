from django import template

from apps.core.support import help_url

register = template.Library()


@register.simple_tag(takes_context=True)
def need_help_url(context, school=None):
    """``{% need_help_url school %}``: the school's WhatsApp once it is known,
    otherwise SchoolCord support."""
    return help_url(school, str(context.get("page_title") or ""))
