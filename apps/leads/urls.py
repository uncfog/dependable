"""The landing page's chat and "Where did you hear about SchoolCord?" (and the
retired poll) (/leads/), and the platform owner's list
(/platform/enquiries/). Both prefixes are in seo.PRIVATE_PATHS."""

from django.urls import path

from . import views

app_name = "leads"

urlpatterns = [
    path("add-your-school/", views.AddSchoolView.as_view(), name="add_school"),
    path("add-your-school/done/", views.AddSchoolDoneView.as_view(), name="add_school_done"),
    path("leads/chat/", views.ChatView.as_view(), name="chat"),
    path("leads/heard/", views.HeardView.as_view(), name="heard"),
    path("leads/poll/", views.PollView.as_view(), name="poll"),
    path("platform/enquiries/", views.PlatformEnquiriesView.as_view(), name="platform"),
    path("platform/enquiries/<int:pk>/handled/", views.HandleEnquiryView.as_view(), name="handle"),
]
