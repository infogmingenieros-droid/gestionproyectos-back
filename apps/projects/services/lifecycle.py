from django.db import DatabaseError, connection, transaction
from django.db.models import Case, CharField, Exists, F, OuterRef, Q, Value, When
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.publications.services import open_publications
from apps.workers.services.access import eligible_workers_in_outer_project_area

from ..models import CLOSED_PROJECT_STATES, Project, ProjectMember, ProjectTeam, Task
from .access import project_for_user, require_admin
from .audit import audit_actor

LIFECYCLE_STATES = {"COMPLETADO": "concluded", "INCONCLUSO": "cancelled", "ARCHIVADO": "cancelled"}


def editable_project(project):
    if project.state_code in CLOSED_PROJECT_STATES:
        raise ValidationError({"detail": "El proyecto está cerrado"})


def with_project_state(projects):
    tasks = Task.objects.filter(project_id=OuterRef("pk"))
    publications = open_publications().filter(project_id=OuterRef("pk"))
    return projects.annotate(effective_state=Case(
        When(~Q(state_code="PENDIENTE"), then=F("state_code")),
        When(Exists(tasks), then=Value("EN_CURSO")),
        When(Exists(publications), then=Value("PUBLICADO")),
        default=F("state_code"), output_field=CharField(),
    ))


def area_projects(projects):
    return with_project_state(projects).exclude(effective_state="PUBLICADO")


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
            assigned_to_viewer=Q(area__active=True) & Exists(eligible.filter(pk=user.pk))
        )
    return projects


def lifecycle_fields(project, user):
    if not hasattr(project, "effectively_assigned"):
        project = with_project_assignments(with_project_state(Project.objects.filter(pk=project.pk)), user).get()
    if project.state_code in LIFECYCLE_STATES:
        state = LIFECYCLE_STATES[project.state_code]
    elif project.effectively_assigned:
        state = "assigned"
    elif project.available:
        state = "available"
    else:
        state = None
    return {
        "state_code": project.effective_state,
        "lifecycle_state": state,
        "sidebar_assigned": getattr(project, "assigned_to_viewer", project.effectively_assigned),
    }


def _save_state(project, state):
    project.state_code = state
    project.updated_at = timezone.now()
    project.save(update_fields=["state_code", "updated_at"])


def start_project(project):
    if project.state_code == "PENDIENTE":
        _save_state(project, "EN_CURSO")


def change_project_state(user, project_id, target):
    require_admin(user)
    if target != "COMPLETADO":
        with audit_actor(user), transaction.atomic():
            project = project_for_user(user, project_id, lock=True)
            editable_project(project)
            if target == "PENDIENTE":
                if Task.objects.filter(project=project).exists():
                    raise ValidationError({"state_code": "Un proyecto con tareas debe permanecer en curso."})
                if not open_publications().filter(project=project).exists():
                    raise ValidationError({"state_code": "Primero abre una convocatoria en Publicaciones."})
            if project.state_code == target:
                return project
            if target not in ("PENDIENTE", "EN_CURSO"):
                raise ValidationError({"state_code": "Estado de proyecto no válido."})
            if target == "EN_CURSO" and not ProjectMember.objects.select_for_update().filter(
                project=project, active=True, project_role="RESPONSABLE", worker__active=True,
            ).exists():
                raise ValidationError({"state_code": "Para iniciar el proyecto necesitas un responsable activo."})
            _save_state(project, target)
            return project

    project = project_for_user(user, project_id)
    if project.state_code == "COMPLETADO":
        return project
    editable_project(project)
    if not connection.get_autocommit():
        raise RuntimeError("El procedimiento de conclusión administra su propia transacción.")
    if project.state_code == "PENDIENTE":
        with audit_actor(user), transaction.atomic():
            project = project_for_user(user, project_id, lock=True)
            editable_project(project)
            if not Task.objects.filter(project=project).exists():
                raise ValidationError({"lifecycle_state": "El proyecto debe tener tareas antes de concluirlo."})
            start_project(project)
    return _transition_project(user, project, target)


def reopen_project(user, project_id, area_id):
    require_admin(user)
    project = project_for_user(user, project_id)
    if project.area_id != area_id:
        raise ValidationError({"area_id": "El proyecto no pertenece al área seleccionada."})
    if project.state_code != "COMPLETADO":
        raise ValidationError({"state_code": "Solo puedes reabrir un proyecto concluido."})
    return _transition_project(user, project, "EN_CURSO")


def _transition_project(user, project, target):
    if not connection.get_autocommit():
        raise RuntimeError("El procedimiento de estado administra su propia transacción.")
    with audit_actor(user), connection.cursor() as cursor:
        try:
            cursor.execute("CALL sp_cambiar_estado_proyecto(%s, %s)", [project.pk, target])
        except DatabaseError as exc:
            if not exc.args or exc.args[0] != 1644:
                raise
            raise ValidationError({"lifecycle_state": exc.args[1]}) from exc
    project.state_code = target
    return project


def set_project_lifecycle(user, project_id, target):
    if target == "concluded":
        change_project_state(user, project_id, "COMPLETADO")
        return "concluded"
    require_admin(user)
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
