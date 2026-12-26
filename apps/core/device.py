"""Telling an Android phone from an iPhone, in the one place that needs to.

Nothing here decides what a page contains -- that stays the same for every
device (apps.core.navigation already answers that question). This only answers
a presentation question: which phone-style classes to draw the shell in, so an
Android visitor gets Material-flavoured chrome (a bottom app bar, flat lists,
filter chips) and an iPhone visitor gets iOS-flavoured chrome (a floating tab
bar, grouped cards, large titles) over the same navy-and-mint tokens and the
same data.

Desktop and anything we don't recognise keep today's shell untouched.
"""

from __future__ import annotations

ANDROID = "android"
IOS = "ios"
OTHER = "other"

#: The query-string override, for testing a style without that phone in hand.
#: Only honoured with DEBUG on (see detect_platform) -- it is a developer tool,
#: not something a visitor's URL should be able to flip.
QUERY_OVERRIDE = "platform"
VALID_PLATFORMS = (ANDROID, IOS, OTHER)


def platform_from_user_agent(user_agent: str) -> str:
    """Android or iOS from a User-Agent string, or OTHER for anything else.

    Checked in this order because some Android browsers' strings also contain
    "like Mac" style tokens from spoofing older engines -- "Android" is the more
    specific and reliable signal, so it is tried first. iPadOS 13+ identifies as
    a Mac with a mouse by default, but still carries "Macintosh" with no
    "Windows"/"Linux" alongside touch support; without a request's touch
    capability here, iPad traffic is a desktop unless its UA still says iPad
    (the classic string), which the "iPad|iPhone|iPod" check below catches.
    """
    ua = (user_agent or "").lower()
    if "android" in ua:
        return ANDROID
    if "iphone" in ua or "ipad" in ua or "ipod" in ua:
        return IOS
    return OTHER


def detect_platform(request) -> str:
    """The platform this request should be rendered for.

    ``?platform=android|ios|other`` overrides detection, but only when
    ``DEBUG`` is on: it exists to preview a style during development, never as
    something a real visitor's link could set.
    """
    from django.conf import settings

    if settings.DEBUG:
        override = request.GET.get(QUERY_OVERRIDE)
        if override in VALID_PLATFORMS:
            return override
    return platform_from_user_agent(request.META.get("HTTP_USER_AGENT", ""))


def device_platform(request) -> dict:
    """Context processor: ``device_platform`` is "android", "ios" or "other"."""
    return {"device_platform": detect_platform(request)}
