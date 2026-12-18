from django.db import DatabaseError, connection, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.workers.services.access import eligible_workers_in_outer_project_area

from ..models import CLOSED_PROJECT_STATES, Project, ProjectMember, ProjectTeam
from .access import project_for_user, require_admin
from .audit import audit_actor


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


def _conclude_project(user, project_id):
    project = project_for_user(user, project_id)
    if project.state_code == "COMPLETADO":
        return "concluded"
    editable_project(project)
    if not connection.get_autocommit():
        raise RuntimeError("El procedimiento de conclusión administra su propia transacción.")
    with audit_actor(user), connection.cursor() as cursor:
        try:
            cursor.execute("CALL sp_cambiar_estado_proyecto(%s, 'COMPLETADO')", [project.pk])
        except DatabaseError as exc:
            if not exc.args or exc.args[0] != 1644:
                raise
            raise ValidationError({"lifecycle_state": exc.args[1]}) from exc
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
