from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from ..models import (
    ProjectFavorite,
    QuickTaskOperation,
    Task,
    TaskAssignee,
    TaskFavorite,
)
from .access import (
    project_for_user,
    require_task_permission,
    task_for_user,
    visible_projects,
)
from .audit import audit_actor, record_activity
from .lifecycle import area_projects
from .scheduling import SCHEDULE_FIELDS, validate_family, validate_incident
from .tasks import editable_project, validate_dates


def favorites(user):
    projects = area_projects(visible_projects(user)).exclude(state_code="COMPLETADO")
    project_rows = ProjectFavorite.objects.filter(user=user, project__in=projects).values_list(
        "added_at", "id", "project_id", "project__name"
    )
    tasks = TaskFavorite.objects.filter(user=user, task__project__in=projects, task__archived=False)
    if user.global_role != "ADMINISTRADOR":
        additional = TaskAssignee.objects.filter(worker_id=user.pk).values("task_id")
        tasks = tasks.filter(Q(task__responsible_id=user.pk) | Q(task_id__in=additional))
    rows = [(at, pk, project, None, name) for at, pk, project, name in project_rows]
    rows.extend(tasks.values_list("added_at", "id", "task__project_id", "task_id", "task__name"))
    return [{"project_id": p, "task_id": t, "name": name} for _, _, p, t, name in sorted(rows, key=lambda row: row[:2])]


def set_task_favorite(user, project_id, task_id, enabled):
    with transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        task = task_for_user(user, project, task_id)
        if enabled:
            TaskFavorite.objects.get_or_create(user=user, task=task)
        else:
            TaskFavorite.objects.filter(user=user, task=task).delete()


def task_revision(task):
    return task.quick_revision


def operate(user, project_id, task_id, key, action, revision):
    with transaction.atomic(), audit_actor(user):
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        previous = QuickTaskOperation.objects.filter(pk=key, user=user, task_id=task_id, task__project=project).first()
        if previous:
            if previous.action != action:
                raise ValidationError("Esta operación ya se utilizó.")
            require_task_permission(user, project, task_for_user(user, project, task_id), "worker_edit")
            return previous
        task = task_for_user(user, project, task_id, lock=True)
        if task_revision(task) != revision:
            raise ValidationError("La tarea cambió. Vuelve a abrir el menú.")
        require_task_permission(user, project, task, "worker_edit")
        if task.start_date is None:
            raise ValidationError("La tarea ya está desprogramada.")
        original = Task.objects.get(pk=task.pk)
        before = {k: str(getattr(task, k)) if getattr(task, k) is not None else None for k in SCHEDULE_FIELDS}
        task.start_date = task.due_date = None
        validate_incident(task, previous=original)
        fields = list(SCHEDULE_FIELDS)
        task.updated_at = timezone.now()
        task.save(update_fields=[*fields, "updated_at"])
        task.refresh_from_db()
        record_activity(task, action)
        return QuickTaskOperation.objects.create(
            id=key,
            user=user,
            task=task,
            before=before,
            action=action,
            revision=task_revision(task),
            expires=timezone.now() + timedelta(seconds=10),
        )


def undo(user, project_id, task_id, key):
    with transaction.atomic(), audit_actor(user):
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        op = (
            QuickTaskOperation.objects.select_for_update()
            .filter(pk=key, user=user, task_id=task_id, task__project=project)
            .first()
        )
        if op is None:
            raise NotFound()
        if timezone.now() >= op.expires:
            raise ValidationError("El plazo para deshacer venció.")
        task = task_for_user(user, project, task_id, lock=True)
        require_task_permission(user, project, task, "worker_edit")
        if op.undone:
            return
        if task_revision(task) != op.revision:
            raise ValidationError("La tarea cambió después de la operación.")
        original = Task.objects.get(pk=task.pk)
        for field, value in op.before.items():
            setattr(task, field, Task._meta.get_field(field).to_python(value))
        validate_dates(project, task.start_date, task.due_date, task.parent, task)
        validate_family(project, task)
        validate_incident(task, previous=original)
        fields = list(SCHEDULE_FIELDS)
        task.updated_at = timezone.now()
        task.save(update_fields=[*fields, "updated_at"])
        record_activity(task, "undo_" + op.action)
        op.undone = True
        op.save(update_fields=["undone"])
