from django.db.models import Exists, OuterRef, Q

from apps.organization.models import Area
from apps.pagination import cursor_page
from apps.workers.services.areas import authorized_areas

from ..models import ProjectMember
from .access import visible_projects
from .lifecycle import area_projects, with_project_assignments
from .projects import project_snapshots


def project_queryset(user, query):
    members = ProjectMember.objects.filter(project_id=OuterRef("pk"), active=True)
    projects = area_projects(visible_projects(user)).select_related("area").annotate(has_associated_workers=Exists(members))
    for word in query["search"].split():
        projects = projects.filter(Q(name__icontains=word) | Q(code__icontains=word) | Q(area__name__icontains=word))
    if "state_code" in query:
        projects = projects.filter(effective_state=query["state_code"])
    for field in ("area_id", "available"):
        if field in query:
            projects = projects.filter(**{field: query[field]})
    if "project_id" in query:
        projects = projects.filter(pk=query["project_id"])
    if "associated" in query:
        projects = projects.filter(has_associated_workers=query["associated"])
    return with_project_assignments(projects, user)


def project_page(user, query):
    return cursor_page(
        project_queryset(user, query), query=query, user=user, resource="projects",
        serialize=lambda rows: project_snapshots(rows, user),
    )


def project_area_page(user, query):
    if user.global_role == "ADMINISTRADOR":
        areas = Area.objects.filter(active=True)
    else:
        areas = authorized_areas(user)
    if "area_id" in query:
        areas = areas.filter(pk=query["area_id"])
    search = query.get("search", "").strip()
    if search:
        for word in search.split():
            areas = areas.filter(name__icontains=word)
    return cursor_page(
        areas.order_by("name"), query=query, user=user, resource="project-areas",
        serialize=lambda rows: [{"id": area.pk, "name": area.name} for area in rows],
    )
