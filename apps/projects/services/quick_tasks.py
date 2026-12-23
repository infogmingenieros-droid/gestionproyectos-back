from datetime import timedelta
from uuid import NAMESPACE_URL, uuid5

from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from ..models import (
    ProjectFavorite,
    Task,
    TaskActivity,
    TaskAssignee,
    TaskFavorite,
)
from .access import (
    project_for_user,
    require_task_deletion,
    require_task_permission,
    task_for_user,
    visible_projects,
)
from .audit import audit_actor, record_activity
from .lifecycle import area_projects
from .scheduling import SCHEDULE_FIELDS, validate_family, validate_incident
from .tasks import archive_tree, editable_project, restore_tree, validate_dates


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


def _operation_task(user, project, task_id, action):
    if action == "archive":
        require_task_deletion(user, project)
        task = Task.all_objects.select_for_update().filter(project=project, pk=task_id).first()
        if not task:
            raise NotFound()
        return task
    task = task_for_user(user, project, task_id, lock=True)
    require_task_permission(user, project, task, "worker_edit")
    return task


UNDO_WINDOW = timedelta(seconds=10)
TOKEN_SALT = "projects.quick-task.undo.v1"


def _operation_id(user, project_id, task_id, key, *, undoing=False):
    scope = f"gm/quick/{user.pk}/{project_id}/{task_id}/{key}"
    return str(uuid5(NAMESPACE_URL, scope + ("/undo" if undoing else "")))


def _event(user, project_id, task_id, operation_id):
    return TaskActivity.objects.filter(
        task_id=task_id, project_id=project_id, actor_id=user.pk, operation_id=operation_id,
        action__in=("archive", "unschedule"),
    ).first()


def _was_undone(event, undo_id):
    return TaskActivity.objects.filter(
        task_id=event.task_id, operation_id=undo_id, action="undo_" + event.action,
    ).exists()


def _receipt(event, key, undone=False):
    expires = event.created_at + UNDO_WINDOW
    remaining = max(0, int((expires - timezone.now()).total_seconds() * 1000))
    token = None
    if remaining and not undone:
        token = signing.Signer(salt=TOKEN_SALT).sign_object([event.operation_id, event.pk, expires.timestamp()])
    return {
        "key": key, "action": event.action, "expires": expires,
        "remaining_ms": remaining, "undone": undone, "token": token,
    }


def operate(user, project_id, task_id, key, action, revision):
    operation_id = _operation_id(user, project_id, task_id, key)
    with transaction.atomic(), audit_actor(user, operation_id=operation_id):
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        previous = _event(user, project_id, task_id, operation_id)
        if previous:
            if previous.action != action or previous.new_value["request_revision"] != revision:
                raise ValidationError("Esta operación ya se utilizó.")
            _operation_task(user, project, task_id, action)
            undo_id = _operation_id(user, project_id, task_id, key, undoing=True)
            return _receipt(previous, key, _was_undone(previous, undo_id))
        task = _operation_task(user, project, task_id, action)
        if task.archived:
            raise NotFound("Tarea no disponible")
        if task_revision(task) != revision:
            raise ValidationError("La tarea cambió. Vuelve a abrir el menú.")
        if action == "archive":
            before = archive_tree(project, task, reversible=True)
        elif action == "unschedule":
            if task.start_date is None:
                raise ValidationError("La tarea ya está desprogramada.")
            original = Task.objects.get(pk=task.pk)
            before = {k: str(getattr(task, k)) if getattr(task, k) is not None else None for k in SCHEDULE_FIELDS}
            task.start_date = task.due_date = None
            validate_incident(task, previous=original)
            fields = list(SCHEDULE_FIELDS)
            task.updated_at = timezone.now()
            task.save(update_fields=[*fields, "updated_at"])
        else:
            raise ValidationError("Acción no válida.")
        task.refresh_from_db()
        event = record_activity(
            task, action, old=before or None,
            new={"request_revision": revision, "revision": task_revision(task)},
        )
        event.refresh_from_db(fields=["created_at"])
        return _receipt(event, key)


def undo(user, project_id, task_id, key, token):
    operation_id = _operation_id(user, project_id, task_id, key)
    undo_id = _operation_id(user, project_id, task_id, key, undoing=True)
    try:
        claim = signing.Signer(salt=TOKEN_SALT).unsign_object(token)
    except signing.BadSignature as exc:
        raise ValidationError("El comprobante para deshacer no es válido.") from exc
    with transaction.atomic(), audit_actor(user, operation_id=undo_id):
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        event = _event(user, project_id, task_id, operation_id)
        if not event or claim[:2] != [operation_id, event.pk]:
            raise NotFound()
        task = _operation_task(user, project, task_id, event.action)
        now = timezone.now()
        if now.timestamp() >= claim[2] or now >= event.created_at + UNDO_WINDOW:
            raise ValidationError("El plazo para deshacer venció.")
        if _was_undone(event, undo_id):
            return
        if task_revision(task) != event.new_value["revision"]:
            raise ValidationError("La tarea cambió después de la operación.")
        if event.action == "archive":
            validate_dates(project, task.start_date, task.due_date, task.parent, task)
            restore_tree(project, event.old_value)
        else:
            original = Task.objects.get(pk=task.pk)
            for field in SCHEDULE_FIELDS:
                value = event.old_value[field]
                setattr(task, field, Task._meta.get_field(field).to_python(value))
            validate_dates(project, task.start_date, task.due_date, task.parent, task)
            validate_family(project, task)
            validate_incident(task, previous=original)
            fields = list(SCHEDULE_FIELDS)
            task.updated_at = timezone.now()
            task.save(update_fields=[*fields, "updated_at"])
        record_activity(task, "undo_" + event.action)
