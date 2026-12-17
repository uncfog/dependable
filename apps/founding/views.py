"""Join the Pioneers: the application form (/founding/) and the quote it gives."""

from __future__ import annotations

from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views import View

from apps.core.ratelimit import HOUR, Limit, client_ip

from .forms import FoundingApplicationForm
from .models import FoundingApplication
from .notify import notify_new_application
from .places import button
from .services import apply_quote, page_context

#: Applications from one address in an hour. A school office can share an address,
#: but no one needs to apply more than a few times.
APPLY_CLIENT = Limit("founding-apply-client", 10, HOUR)


class ApplyView(View):
    template_name = "founding/apply.html"

    def _render(self, request, form, status=200):
        return render(request, self.template_name, {
            **page_context(),
            "form": form,
            "button": button(),
            "public_preview": True,
            "page_title": "Join the Pioneers",
        }, status=status)

    def get(self, request):
        return self._render(request, FoundingApplicationForm())

    def post(self, request):
        form = FoundingApplicationForm(request.POST)
        if form.is_bot():
            return HttpResponseRedirect(reverse("founding:apply"))
        if not APPLY_CLIENT.allow(client_ip(request)):
            form.is_valid()
            form.add_error(None, "Too many tries from here. Please message us on WhatsApp instead.")
            return self._render(request, form, status=429)
        if not form.is_valid():
            return self._render(request, form, status=400)
        application = apply_quote(form.save(commit=False))
        # Full up: the same form puts the school on the waitlist for the next group.
        application.waitlist = button()["waitlist"]
        application.save()
        notify_new_application(application)
        return HttpResponseRedirect(reverse("founding:thanks", args=[application.public_id]))


class ThanksView(View):
    template_name = "founding/thanks.html"

    def get(self, request, public_id):
        application = get_object_or_404(FoundingApplication, public_id=public_id)
        return render(request, self.template_name, {
            **page_context(),
            "application": application,
            "public_preview": True,
            "page_title": "Your SchoolCord quote",
        })

