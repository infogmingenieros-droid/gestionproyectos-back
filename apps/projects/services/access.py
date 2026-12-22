from django.db.models import Exists, OuterRef, Q
from rest_framework.exceptions import NotFound, PermissionDenied

from apps.authentication.services.eligibility import account_eligible
from apps.workers.services.areas import authorized_areas

from ..models import (
    CLOSED_PROJECT_STATES,
    Project,
    ProjectFavorite,
    ProjectMember,
    ProjectTeam,
    Task,
    TaskAssignee,
)


def require_admin(user):
    if user.global_role != "ADMINISTRADOR":
        raise PermissionDenied("Esta operación requiere Administrador")


def supervises_project(user, project):
    if user.global_role == "ADMINISTRADOR":
        return True
    return (
        user.global_role == "TRABAJADOR"
        and ProjectMember.objects.filter(
            project=project,
            worker_id=user.pk,
            active=True,
            project_role__in=("RESPONSABLE", "REVISOR"),
        ).exists()
    )


def can_access_project(user, area_id, *, is_member, is_assigned):
    if not account_eligible(user):
        return False
    if user.global_role == "ADMINISTRADOR":
        return True
    return bool(is_member and is_assigned and authorized_areas(user).filter(pk=area_id).exists())


def can_supervise_project(user, area_id, *, is_member, project_role):
    if not account_eligible(user):
        return False
    if user.global_role == "ADMINISTRADOR":
        return True
    return bool(
        is_member
        and project_role in ("RESPONSABLE", "REVISOR")
        and authorized_areas(user).filter(pk=area_id).exists()
    )


def visible_projects(user, *, assigned_only=False):
    projects = Project.objects.filter(archived=False).exclude(state_code="ARCHIVADO")
    if user.global_role == "ADMINISTRADOR":
        return projects
    if user.global_role != "TRABAJADOR":
        raise PermissionDenied("Cuenta no autorizada")
    areas = authorized_areas(user).values_list("pk", flat=True)
    members = ProjectMember.objects.filter(project_id=OuterRef("pk"), worker_id=user.pk)
    assigned_teams = ProjectTeam.objects.filter(
        project_id=OuterRef("pk"),
        team__members__worker_id=user.pk,
        team__members__left_date__isnull=True,
    )
    projects = projects.filter(area_id__in=areas).annotate(
        is_member=Exists(members.filter(active=True)),
        is_team_member=Exists(assigned_teams),
    )
    access = Q(is_member=True) | Q(is_team_member=True)
    if not assigned_only:
        projects = projects.alias(revoked_member=Exists(members.filter(active=False)))
        access |= Q(available=True, revoked_member=False)
    return projects.filter(access)


def project_for_user(user, project_id, lock=False):
    queryset = visible_projects(user).annotate(
        is_favorite=Exists(ProjectFavorite.objects.filter(project_id=OuterRef("pk"), user=user)),
        has_associated_workers=Exists(ProjectMember.objects.filter(project_id=OuterRef("pk"), active=True)),
    )
    if user.global_role == "TRABAJADOR":
        from .lifecycle import area_projects
        queryset = area_projects(queryset)
    if lock:
        queryset = queryset.select_for_update()
    else:
        queryset = queryset.select_related("area")
    project = queryset.filter(pk=project_id).first()
    if project is None:
        raise NotFound("Proyecto no disponible")
    return project


def assigned_to(tasks, worker_id):
    assignments = TaskAssignee.objects.filter(task_id=OuterRef("pk"), worker_id=worker_id)
    return tasks.annotate(is_additional_assignee=Exists(assignments)).filter(
        Q(responsible_id=worker_id) | Q(is_additional_assignee=True)
    )


def visible_tasks(user, tasks):
    tasks = tasks.filter(archived=False)
    if user.global_role == "ADMINISTRADOR":
        return tasks
    assignments = TaskAssignee.objects.filter(task_id=OuterRef("pk"), worker_id=user.pk)
    return tasks.annotate(is_additional_assignee=Exists(assignments)).filter(
        Q(responsible_id=user.pk) | Q(is_additional_assignee=True)
    )


def tasks_for_user(user, project):
    return visible_tasks(user, Task.objects.filter(project=project))


def task_for_user(user, project, task_id, lock=False):
    queryset = tasks_for_user(user, project)
    if lock:
        queryset = queryset.select_for_update()
    task = queryset.filter(pk=task_id).first()
    if task is None:
        raise NotFound("Tarea no disponible")
    return task


def require_task_permission(user, project, task, permission):
    if supervises_project(user, project):
        return
    assigned = task.responsible_id == user.pk or TaskAssignee.objects.filter(
        task=task, worker_id=user.pk,
    ).exists()
    if user.global_role != "TRABAJADOR" or not assigned or not getattr(project, permission):
        raise PermissionDenied("No tienes permiso para modificar esta tarea")
    if not ProjectMember.objects.filter(project=project, worker_id=user.pk, active=True).exists():
        raise PermissionDenied("Se requiere participación activa en el proyecto")


def require_task_deletion(user, project):
    if user.global_role == "ADMINISTRADOR":
        return
    if ProjectMember.objects.filter(project=project, worker_id=user.pk, active=True).exists():
        return
    raise PermissionDenied("Solo el Administrador o los integrantes activos del proyecto pueden eliminar tareas")


def can_create_tasks(user, project):
    if project.state_code in CLOSED_PROJECT_STATES:
        return False
    if user.global_role == "ADMINISTRADOR":
        return True
    if user.global_role != "TRABAJADOR":
        return False
    member = ProjectMember.objects.filter(
        project=project,
        worker_id=user.pk,
        active=True,
        worker__active=True,
    ).exists()
    return bool(member and (project.worker_create or supervises_project(user, project)))


def require_task_creation(user, project):
    if not can_create_tasks(user, project):
        raise PermissionDenied("Se requiere permiso de creación y participación activa en el proyecto")
