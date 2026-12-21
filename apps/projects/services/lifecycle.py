from django.db import connection, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.workers.services.access import eligible_workers_in_outer_project_area

from ..models import CLOSED_PROJECT_STATES, Project, ProjectMember, ProjectTeam, Task
from .access import project_for_user, require_admin
from .audit import audit_actor
from .state_categories import task_category_rules


LIFECYCLE_STATES = {"COMPLETADO": "concluded", "INCONCLUSO": "cancelled", "ARCHIVADO": "cancelled"}


def editable_project(project):
    if project.state_code in CLOSED_PROJECT_STATES:
        raise ValidationError({"detail": "El proyecto está cerrado"})


def with_project_assignments(projects, user):
    project_id = OuterRef(OuterRef("pk"))
    direct = ProjectMember.objects.filter(project_id=project_id, worker_id=OuterRef("pk"), active=True)
    teams = ProjectTeam.objects.filter(
        project_id=project_id, team__active=True, team__area_id=F("project__area_id"),
        team__members__worker_id=OuterRef("pk"), team__members__left_date__isnull=True,
        team__members__joined_date__lte=timezone.localdate(),
    )
    eligible = eligible_workers_in_outer_project_area().filter(Exists(direct) | Exists(teams))
    projects = projects.annotate(effectively_assigned=Q(area__active=True) & Exists(eligible))
    if user.global_role == "TRABAJADOR":
        projects = projects.annotate(
            assigned_to_viewer=Q(area__active=True) & Exists(eligible.filter(pk=user.worker_id))
        )
    return projects


def lifecycle_fields(project, user):
    if not hasattr(project, "effectively_assigned"):
        project = with_project_assignments(Project.objects.filter(pk=project.pk), user).get()
    if project.state_code in LIFECYCLE_STATES:
        state = LIFECYCLE_STATES[project.state_code]
    elif project.effectively_assigned:
        state = "assigned"
    elif project.available:
        state = "available"
    else:
        state = None
    return {
        "lifecycle_state": state,
        "sidebar_assigned": getattr(project, "assigned_to_viewer", project.effectively_assigned),
    }


def _project_has_open_tasks(project):
    categories = task_category_rules(project)
    return any(
        categories.get(code, "active") != "closed"
        for code in Task.objects.filter(project_id=project.pk).values_list("state_code", flat=True)
    )


def _project_has_completed_leaf(project):
    children = Task.objects.filter(parent_id=OuterRef("pk"))
    return (
        Task.objects.filter(project_id=project.pk)
        .exclude(state_code="CANCELADA")
        .filter(~Exists(children))
        .exists()
    )


def _project_has_pending_required_deliverable(project_id):
    with connection.cursor() as cursor:
        cursor.execute(
            '''
            SELECT 1
            FROM v_estado_entregable
            WHERE proyecto_id = %s AND obligatorio = 1 AND estado_revision <> 'APROBADO'
            LIMIT 1
            ''',
            [project_id],
        )
        return cursor.fetchone() is not None


def _validate_project_completion(project):
    if project.state_code != "EN_CURSO":
        raise ValidationError({"lifecycle_state": "Transicion de proyecto no permitida."})
    if _project_has_open_tasks(project):
        raise ValidationError(
            {"lifecycle_state": "Todas las tareas y subtareas vigentes deben pertenecer a Cerrado."}
        )
    if not _project_has_completed_leaf(project):
        raise ValidationError(
            {"lifecycle_state": "El proyecto no tiene trabajo completado para justificar su finalizacion."}
        )
    if _project_has_pending_required_deliverable(project.pk):
        raise ValidationError(
            {"lifecycle_state": "Hay entregables obligatorios sin aprobar en su ultima version."}
        )


def _conclude_project(user, project_id):
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        if project.state_code == "COMPLETADO":
            return "concluded"
        editable_project(project)
        _validate_project_completion(project)
        project.state_code = "COMPLETADO"
        project.updated_at = timezone.now()
        project.save(update_fields=["state_code", "updated_at"])
    return "concluded"


def set_project_lifecycle(user, project_id, target):
    require_admin(user)
    if target == "concluded":
        return _conclude_project(user, project_id)
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        current = lifecycle_fields(project, user)["lifecycle_state"]
        if current == target:
            return target
        if target != "available":
            raise ValidationError({"lifecycle_state": "Asigna trabajadores o equipos mediante Participantes."})
        if current == "assigned":
            raise ValidationError({"lifecycle_state": "El proyecto tiene participantes asignados."})
        project.available = True
        project.updated_at = timezone.now()
        project.save(update_fields=["available", "updated_at"])
    return target
