from django.urls import path

from .views import (
    PublicationOptionsView,
    PublicationApplyView,
    PublicationDetailView,
    PublicationListView,
)


urlpatterns = [
    path("", PublicationListView.as_view()),
    path("options/", PublicationOptionsView.as_view()),
    path("<int:publication_id>/", PublicationDetailView.as_view()),
    path("<int:publication_id>/apply/", PublicationApplyView.as_view()),
]