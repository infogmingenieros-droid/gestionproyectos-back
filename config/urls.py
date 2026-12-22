from django.db import connection
from django.http import JsonResponse
from django.urls import include, path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularSwaggerView,
)

from apps.projects.views import ProjectEstadoDetailView


def health(_request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"ok": True})


urlpatterns = [
    path("api/health/", health),
    path("api/auth/", include("apps.authentication.urls")),
    path("api/organization/", include("apps.organization.urls")),
    path("api/teams/", include("apps.teams.urls")),
    path("api/projects/", include("apps.projects.urls")),
    path("api/my-work/", include("apps.projects.urls_my_work")),
    path("api/publications/", include("apps.publications.urls")),
    path("api/estados/<int:estado_id>/", ProjectEstadoDetailView.as_view()),
    path("api/", include("apps.workers.urls")),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="schema"),
        name="swagger-ui",
    ),
]
