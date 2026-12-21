from django.db import connection, transaction
from django.db.models import Case, CharField, Exists, F, OuterRef, Q, Value, When
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.publications.models import PublicationAssignment
from apps.publications.services import open_publications
from apps.workers.services.access import eligible_workers_in_outer_project_area

from ..models import CLOSED_PROJECT_STATES, Project, ProjectMember, ProjectTeam, Task
from .access import project_for_user, require_admin
from .audit import audit_actor
from .state_categories import task_category_rules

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


def _require_responsible(project):
    if not ProjectMember.objects.select_for_update().filter(
        project=project, active=True, project_role="RESPONSABLE", worker__active=True,
    ).exists():
        raise ValidationError({"state_code": "El proyecto requiere un responsable activo."})


def change_project_state(user, project_id, target):
    require_admin(user)
    if target == "COMPLETADO":
        return _conclude_project(user, project_id, allow_existing_work=True)
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        if target == "PENDIENTE":
            if Task.objects.filter(project=project).exists():
                raise ValidationError({"state_code": "Un proyecto con tareas debe permanecer en curso."})
            if not open_publications().filter(project=project).exists():
                raise ValidationError({"state_code": "Primero abre una convocatoria en Publicaciones."})
        elif target != "EN_CURSO":
            raise ValidationError({"state_code": "Estado de proyecto no válido."})
        if project.state_code != target:
            if target == "EN_CURSO":
                _require_responsible(project)
            _save_state(project, target)
        return project


def reopen_project(user, project_id, area_id):
    require_admin(user)
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        if project.area_id != area_id:
            raise ValidationError({"area_id": "El proyecto no pertenece al área seleccionada."})
        if project.state_code != "COMPLETADO":
            raise ValidationError({"state_code": "Solo puedes reabrir un proyecto concluido."})
        _require_responsible(project)
        if PublicationAssignment.objects.select_for_update().filter(
            project=project, cancelled=False, end_date__gte=timezone.localdate(),
        ).exists():
            raise ValidationError({"state_code": "Anule las reservas vigentes o futuras antes de reabrir el proyecto."})
        _save_state(project, "EN_CURSO")
        return project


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


def _conclude_project(user, project_id, *, allow_existing_work=False):
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        if project.state_code == "COMPLETADO":
            return project
        editable_project(project)
        if allow_existing_work and project.state_code == "PENDIENTE":
            if not Task.objects.filter(project=project).exists():
                raise ValidationError({"lifecycle_state": "El proyecto debe tener tareas antes de concluirlo."})
            start_project(project)
        _validate_project_completion(project)
        _save_state(project, "COMPLETADO")
        return project


def set_project_lifecycle(user, project_id, target):
    require_admin(user)
    if target == "concluded":
        _conclude_project(user, project_id)
        return "concluded"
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
