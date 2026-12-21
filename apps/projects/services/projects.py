from uuid import uuid4

from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from apps.organization.models import Area
from apps.organization.services.areas import active_area_ids
from apps.workers.models import Worker
from apps.workers.services.access import eligible_workers

from ..models import (
    CLOSED_PROJECT_STATES,
    Project,
    ProjectFavorite,
    ProjectMember,
    ProjectRequirement,
    ProjectTaskStatus,
    ProjectTeam,
)
from .access import can_create_tasks, require_admin, supervises_project
from .audit import audit_actor
from .lifecycle import change_project_state, editable_project, lifecycle_fields
from .statuses import status_configuration


def project_areas(project):
    area = getattr(project, "area", None)
    if area is None:
        area = Area.objects.filter(pk=project.area_id).first()
    return [{"id": area.pk, "name": area.name}] if area else []


def eligible_project_workers(project):
    area = getattr(project, "area", None)
    if area is None or not area.active:
        return Worker.objects.none()
    return eligible_workers([area.pk], assume_active=True)


def project_snapshot(project, user, detailed=False, *, areas=None, create_tasks=None, assign_tasks=None):
    admin = user.global_role == "ADMINISTRADOR"
    has_associated_workers = getattr(project, "has_associated_workers", None)
    if has_associated_workers is None:
        has_associated_workers = ProjectMember.objects.filter(project=project, active=True).exists()
    result = {
        "id": project.pk,
        "name": project.name,
        "description": project.description or "",
        "start_date": project.start_date,
        "end_date": project.end_date,
        "available": project.available,
        **lifecycle_fields(project, user),
        "has_associated_workers": has_associated_workers,
        "areas": project_areas(project) if areas is None else areas,
        "worker_edit": project.worker_edit,
        "worker_state": project.worker_state,
        "worker_create": project.worker_create,
        "permissions": {
            "manage": admin and project.state_code not in CLOSED_PROJECT_STATES,
            "create_tasks": can_create_tasks(user, project) if create_tasks is None else create_tasks,
            "assign_tasks": supervises_project(user, project) if assign_tasks is None else assign_tasks,
        },
    }
    if detailed:
        is_favorite = getattr(project, "is_favorite", None)
        result["is_favorite"] = (
            is_favorite
            if is_favorite is not None
            else ProjectFavorite.objects.filter(project=project, user=user).exists()
        )
        members = ProjectMember.objects.filter(project=project, active=True, worker__in=eligible_project_workers(project))
        if not admin:
            members = members.filter(worker_id=user.pk)
        result["participants"] = [
            {
                "id": member.worker_id,
                "name": f"{member.worker.first_names} {member.worker.last_names}",
                "role": member.project_role,
            }
            for member in members.select_related("worker")
        ]
        result["requirements"] = list(ProjectRequirement.objects.filter(project=project).values("id", "name", "kind"))
        result["task_states"] = status_configuration(project, user, full=False)
    return result


def project_snapshots(projects, user):
    projects = list(projects)
    role = user.global_role
    memberships = {}
    if role == "TRABAJADOR":
        memberships = dict(
            ProjectMember.objects.filter(
                project__in=projects,
                worker_id=user.pk,
                active=True,
                worker__active=True,
            ).values_list("project_id", "project_role")
        )
    return [
        project_snapshot(
            project,
            user,
            areas=[{"id": project.area_id, "name": project.area.name}],
            create_tasks=project.state_code not in CLOSED_PROJECT_STATES
            and (
                role == "ADMINISTRADOR"
                or (
                    role == "TRABAJADOR"
                    and (project.worker_create or memberships.get(project.pk) in ("RESPONSABLE", "REVISOR"))
                    and project.pk in memberships
                )
            ),
            assign_tasks=role == "ADMINISTRADOR"
            or memberships.get(project.pk) in ("RESPONSABLE", "REVISOR"),
        )
        for project in projects
    ]


def set_project_member_role(user, project_id, worker_id, role):
    require_admin(user)
    with transaction.atomic():
        project = Project.objects.select_for_update().filter(pk=project_id).first()
        if project is None:
            raise NotFound("Proyecto no disponible")
        editable_project(project)
        member = (
            ProjectMember.objects.select_for_update()
            .filter(project=project, worker_id=worker_id, active=True)
            .first()
        )
        if member is None:
            raise NotFound("El trabajador no es integrante activo del proyecto")
        member.project_role = role
        member.save(update_fields=["project_role"])
    return project_snapshot(project, user, detailed=True)["participants"]


def create_project(user, data):
    from .statuses import resolve_states
    from .teams import team_options
    require_admin(user)
    if len(data.get("area_ids", [])) != 1:
        raise ValidationError({"area_ids": "Selecciona exactamente un área"})
    area_id = data["area_ids"][0]
    end_date = data.get("end_date")
    with audit_actor(user), transaction.atomic():
        ProjectTaskStatus.objects.exists()
        start_date = timezone.localdate()
        if end_date is not None and end_date < start_date:
            raise ValidationError({"end_date": "La fecha final no puede ser anterior al inicio"})
        list(Area.objects.select_for_update().filter(pk__in=data["area_ids"]).order_by("pk"))
        areas = active_area_ids(data["area_ids"])
        worker_ids = data.get("worker_ids", [])
        team_ids = data.get("team_ids", [])
        if data.get("participant_source", "workers") == "teams":
            teams = team_options(area_id, ids=team_ids, lock=True)
            if any(not team["eligible_count"] for team in teams):
                raise ValidationError({"team_ids": "Cada equipo seleccionado debe aportar integrantes elegibles"})
            worker_ids = sorted({person["id"] for team in teams for person in team["members"] if person["eligible"]})
        list(Worker.objects.select_for_update().filter(pk__in=worker_ids).order_by("pk"))
        workers = list(eligible_workers(areas).filter(pk__in=worker_ids))
        if len(workers) != len(worker_ids):
            raise ValidationError({"worker_ids": "Hay trabajadores no elegibles para el área seleccionada"})
        project = Project.objects.create(
            code=f"GM-{uuid4().hex}",
            name=data["name"],
            description=data["description"],
            area_id=area_id,
            start_date=start_date,
            end_date=end_date,
            available=data["mode"] == "available",
            worker_edit=data["worker_contribute"],
            worker_create=data["worker_contribute"],
            worker_state=data["worker_contribute"],
            created_by=user,
            created_at=timezone.now(),
            updated_at=timezone.now(),
        )
        member_ids = {worker.pk for worker in workers}
        if user.pk not in member_ids:
            ProjectMember.objects.create(project=project, worker=user, project_role="RESPONSABLE")
            member_ids.add(user.pk)
        ProjectMember.objects.bulk_create([ProjectMember(project=project, worker=worker) for worker in workers if worker.pk != user.pk])
        ProjectTeam.objects.bulk_create([ProjectTeam(project=project, team_id=pk) for pk in team_ids])
        if "initial_task_states" in data:
            resolved, _ = resolve_states(project, [{**state, "code": f"draft_{index}"} for index, state in enumerate(data["initial_task_states"])])
            ProjectTaskStatus.objects.bulk_create([ProjectTaskStatus(project=project, position=index, **state) for index, state in enumerate(resolved)])
    return project


def set_project_contribution(user, project_id, enabled):
    from .access import project_for_user

    require_admin(user)
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        project.worker_edit = project.worker_create = project.worker_state = enabled
        project.updated_at = timezone.now()
        project.save(update_fields=["worker_edit", "worker_create", "worker_state", "updated_at"])
    return project


def update_project(user, project_id, data):
    if "state_code" in data:
        project = change_project_state(user, project_id, data["state_code"])
        return project_snapshot(project, user, detailed=True)
    require_admin(user)
    with audit_actor(user), transaction.atomic():
        project = Project.objects.select_for_update().filter(pk=project_id).first()
        if project is None:
            raise NotFound("Proyecto no disponible")
        editable_project(project)
        if "name" in data:
            name = data["name"].strip()
            if not name:
                raise ValidationError({"name": "El proyecto necesita un nombre"})
            project.name = name
        if "description" in data:
            project.description = data["description"]
        if "area_ids" in data:
            area = Area.objects.filter(pk=data["area_ids"][0], active=True).first()
            if area is None:
                raise ValidationError({"area_ids": "Selecciona un área activa válida"})
            project.area = area
        if "start_date" in data:
            start_date = data["start_date"]
            end_date = data.get("end_date", project.end_date)
            if start_date is not None and end_date is not None and end_date < start_date:
                raise ValidationError({"start_date": "La fecha inicial no puede ser posterior a la fecha final"})
            project.start_date = start_date
        if "end_date" in data:
            end_date = data["end_date"]
            if end_date is not None and project.start_date and end_date < project.start_date:
                raise ValidationError({"end_date": "La fecha final no puede ser anterior al inicio"})
            project.end_date = end_date
        if "worker_contribute" in data:
            project.worker_edit = data["worker_contribute"]
            project.worker_create = data["worker_contribute"]
            project.worker_state = data["worker_contribute"]
        project.updated_at = timezone.now()
        project.save()
    return project_snapshot(project, user, detailed=True)


def archive_project(user, project_id):
    from .access import project_for_user

    require_admin(user)
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        project.state_code = "ARCHIVADO"
        project.updated_at = timezone.now()
        project.save(update_fields=["state_code", "updated_at"])


def add_project_participants(user, project_id, data):
    from .teams import team_options
    require_admin(user)
    with audit_actor(user), transaction.atomic():
        project = Project.objects.select_for_update().filter(pk=project_id).first()
        if project is None:
            raise NotFound("Proyecto no disponible")
        editable_project(project)
        area_id = project.area_id
        areas = active_area_ids([area_id])
        worker_ids = data.get("worker_ids", [])
        team_ids = data.get("team_ids", [])
        if data.get("participant_source", "workers") == "teams":
            teams = team_options(area_id, ids=team_ids, lock=True)
            if any(not team["eligible_count"] for team in teams):
                raise ValidationError({"team_ids": "Cada equipo seleccionado debe aportar integrantes elegibles"})
            worker_ids = sorted({person["id"] for team in teams for person in team["members"] if person["eligible"]})
        list(Worker.objects.select_for_update().filter(pk__in=worker_ids).order_by("pk"))
        workers = list(eligible_workers(areas).filter(pk__in=worker_ids))
        if len(workers) != len(worker_ids):
            raise ValidationError({"worker_ids": "Hay trabajadores no elegibles para el área seleccionada"})
        existing_worker_ids = set(ProjectMember.objects.filter(project=project, worker__in=workers).values_list("worker_id", flat=True))
        new_members = [
            ProjectMember(project=project, worker=worker)
            for worker in workers
            if worker.pk not in existing_worker_ids
        ]
        if new_members:
            ProjectMember.objects.bulk_create(new_members)
        existing_team_ids = set(ProjectTeam.objects.filter(project=project, team_id__in=team_ids).values_list("team_id", flat=True))
        new_teams = [
            ProjectTeam(project=project, team_id=pk)
            for pk in team_ids
            if pk not in existing_team_ids
        ]
        if new_teams:
            ProjectTeam.objects.bulk_create(new_teams)
    return project_snapshot(project, user, detailed=True)



def worker_candidates(area_ids, search):
    if len(area_ids) != 1:
        raise ValidationError({"area_ids": "Selecciona exactamente un área"})
    workers = list(eligible_workers(area_ids, search).order_by("last_names", "first_names")[:100])
    counts = dict(
        ProjectMember.objects.filter(worker__in=workers, active=True).exclude(project__state_code="ARCHIVADO")
        .values("worker_id")
        .annotate(total=Count("project_id", distinct=True))
        .values_list("worker_id", "total")
    )
    result = []
    for worker in workers:
        related = counts.get(worker.pk, 0)
        result.append({"id": worker.pk, "name": f"{worker.first_names} {worker.last_names}", "project_count": related})
    return result
