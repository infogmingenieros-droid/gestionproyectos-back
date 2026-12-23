from collections import defaultdict

from django.db import connection, models, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from ..models import (
    ProjectRequirement,
    ProyectoEstado,
    Task,
    TaskDependency,
    TaskLabel,
    TaskRelation,
    TaskTransition,
)
from ..serializers import validate_labels
from .access import (
    project_for_user,
    require_admin,
    require_task_creation,
    require_task_deletion,
    require_task_permission,
    supervises_project,
    task_for_user,
)
from .activity import activity_values, record_changes, record_state_change
from .audit import audit_actor, record_activity
from .lifecycle import editable_project, start_project
from .project_statuses import category_to_state_code, default_initial_estado, resolve_project_estado
from .state_categories import definition_rules, state_rule
from .assignees import primary_assignee, requested_assignees, save_assignees, validate_assignees
from .dependency_undo import read_undo, restoring_legacy
from .scheduling import SCHEDULE_FIELDS, calendar_candidate, validate_family, validate_incident


def validate_dates(project, start_date, due_date, parent=None, task=None):
    if start_date is None:
        if due_date:
            raise ValidationError({"start_date": "Define el inicio del intervalo."})
        return
    if due_date and (due_date < start_date or (project.end_date and due_date > project.end_date)):
        raise ValidationError({"due_date": "La fecha límite queda fuera del periodo permitido."})
    if project.end_date and start_date > project.end_date:
        raise ValidationError({"start_date": "La tarea debe respetar el fin del proyecto."})
    if project.start_date and start_date < project.start_date:
        raise ValidationError({"start_date": "La tarea debe respetar el inicio del proyecto."})
    if parent and parent.start_date and start_date < parent.start_date:
        raise ValidationError({"start_date": "La subtarea debe respetar el inicio de su tarea padre."})
    if parent and parent.due_date and (start_date > parent.due_date or due_date and due_date > parent.due_date):
        raise ValidationError({"due_date": "La subtarea debe quedar dentro del periodo de su tarea padre."})
    if task and due_date and Task.objects.filter(parent=task, archived=False).filter(
        models.Q(due_date__gt=due_date) | models.Q(start_date__gt=due_date)
    ).exists():
        raise ValidationError({"due_date": "La fecha dejaría subtareas fuera del periodo padre."})
    if task and Task.objects.filter(parent=task, archived=False, start_date__lt=start_date).exists():
        raise ValidationError({"start_date": "El inicio dejaría subtareas fuera del periodo padre."})


def save_labels(task, data):
    from .labels import save_specialties
    if "specialty_ids" in data or "retained_label_ids" in data:
        save_specialties(task, data)
        return
    if "labels" not in data and "requirement_ids" not in data:
        return
    ids = data.get(
        "requirement_ids",
        list(TaskLabel.objects.filter(task=task, requirement__isnull=False).values_list("requirement_id", flat=True)),
    )
    own = data.get("labels", list(TaskLabel.objects.filter(task=task, requirement__isnull=True, specialty__isnull=True).values("name", "kind")))
    requirements = list(ProjectRequirement.objects.filter(project=task.project, pk__in=ids))
    if len(requirements) != len(ids):
        raise ValidationError({"requirement_ids": "Los requisitos deben pertenecer al proyecto."})
    labels = [{"name": item.name, "kind": item.kind} for item in requirements] + own
    validate_labels(labels)
    desired = [TaskLabel(task=task, requirement=item, name=item.name, kind=item.kind) for item in requirements]
    desired += [TaskLabel(task=task, **label) for label in own]

    def label_key(label):
        return label.requirement_id, label.name, label.kind

    existing = {label_key(label): label for label in TaskLabel.objects.filter(task=task, specialty__isnull=True)}
    keys = {label_key(label) for label in desired}
    TaskLabel.objects.filter(pk__in=[label.pk for identity, label in existing.items() if identity not in keys]).delete()
    TaskLabel.objects.bulk_create([label for label in desired if label_key(label) not in existing])


def project_estado_for_task(project, estado_id, state_code):
    return resolve_project_estado(project, estado_id=estado_id, state_code=state_code)


def default_project_estado(project):
    return default_initial_estado(project)


def create_task(user, project_id, data):
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        require_task_creation(user, project)
        assignee_ids = requested_assignees(data)
        estado_input = data.get("estado")
        estado_id = data.get("estado_id") or (estado_input.pk if estado_input is not None else None)
        if estado_id is not None:
            estado = resolve_project_estado(project, estado_id=estado_id)
        elif data.get("state_code"):
            estado = resolve_project_estado(project, state_code=data.get("state_code"))
            if estado is None:
                raise ValidationError({"estado_id": "El estado no pertenece a este proyecto."})
        else:
            estado = default_initial_estado(project)
        state_code = category_to_state_code(estado.categoria)
        data["state_code"] = state_code
        if user.global_role != "ADMINISTRADOR":
            if not supervises_project(user, project):
                if set(assignee_ids) - {user.pk}:
                    raise PermissionDenied(
                        "Solo el Administrador o el coordinador del proyecto pueden asignar tareas a otros trabajadores."
                    )
                assignee_ids = [user.pk]
            if estado.categoria != ProyectoEstado.Categoria.NO_INICIADO:
                raise ValidationError(
                    {"estado_id": "Crea la tarea en un estado por iniciar y usa las transiciones autorizadas para cambiar su estado."}
                )
        reason = (data.get("reason") or "").strip()
        parent = None
        if data["parent_id"]:
            parent = Task.objects.select_related("estado").filter(project=project, pk=data["parent_id"], archived=False).first()
            if parent is None:
                raise ValidationError({"parent_id": "La tarea padre no está disponible en este proyecto."})
            parent_closed = (
                parent.estado.categoria == ProyectoEstado.Categoria.CERRADO
                if parent.estado_id and parent.estado is not None
                else state_rule(project, parent.state_code) in ("COMPLETADA", "CANCELADA")
            )
            if parent_closed:
                raise ValidationError({"parent_id": "La tarea padre está cerrada y no admite subtareas."})
            require_task_permission(user, project, parent, "worker_create")
        schedule = calendar_candidate(Task(start_date=timezone.localdate(), due_date=None), data) if "schedule" in data else None
        if schedule is not None:
            data = {**data, "start_date": schedule.start_date, "due_date": schedule.due_date}
        today = timezone.localdate()
        start_date = data.get("start_date") or max(today, (parent.start_date if parent else project.start_date) or today)
        if start_date < today:
            raise ValidationError({"start_date": "Las tareas nuevas deben iniciar hoy o después."})
        if data.get("due_date") and data["due_date"] < today:
            raise ValidationError({"due_date": "La fecha límite de una tarea nueva no puede preceder a hoy."})
        validate_dates(project, start_date, data.get("due_date"), parent=parent)
        validate_assignees(project, assignee_ids, state_code,
                           "responsible_ids" if "responsible_ids" in data else "responsible_id")
        task = Task.objects.create(
            project=project,
            parent=parent,
            name=data["name"],
            description=data.get("description", "") or None,
            state_code=state_code,
            estado=estado,
            priority=data.get("priority"),
            start_date=start_date,
            due_date=data.get("due_date"),
            responsible_id=primary_assignee(assignee_ids),
            progress=100 if estado.categoria == ProyectoEstado.Categoria.CERRADO else 0,
        )
        validate_family(project, task)
        start_project(project)
        save_assignees(task, assignee_ids)
        save_labels(task, data)
        from .ordering import append_position
        append_position(task)
        created = activity_values(task)
        if reason:
            created["reason"] = reason
        record_activity(task, "created", new=created)
        if parent:
            record_activity(parent, "child_created", new={"id": task.pk, "name": task.name}, related_task_id=task.pk)
    return task


def edit_task(user, project_id, task_id, data):
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        task = task_for_user(user, project, task_id, lock=True)
        task.project = project
        require_task_permission(user, project, task, "worker_edit")
        editable_project(project)
        if "responsible_id" in data or "responsible_ids" in data or "description" in data:
            require_admin(user)
        from .calendar import (
            CALENDAR_FIELDS,
            PRECONDITIONS,
            begin_calendar_edit,
            finish_calendar_edit,
        )
        intent, replayed = begin_calendar_edit(user, task, data)
        if replayed:
            return task
        dates_only = intent is not None and data.keys() <= CALENDAR_FIELDS | PRECONDITIONS | {"reason"}
        before = None if dates_only and connection.vendor == "mysql" else activity_values(task)
        estimate = data.get("estimated_minutes")
        if estimate is not None and (isinstance(estimate, bool) or not isinstance(estimate, int) or not 1 <= estimate <= 2147483647):
            raise ValidationError({"estimated_minutes": "Indica minutos enteros positivos o null."})
        candidate = calendar_candidate(task, data) if intent else task
        calendar_changes = [field for field in SCHEDULE_FIELDS if getattr(candidate, field) != getattr(task, field)]
        if dates_only and not calendar_changes:
            finish_calendar_edit(task, intent)
            return task
        if calendar_changes:
            validate_dates(project, candidate.start_date, candidate.due_date)
            validate_family(project, candidate)
            validate_incident(candidate, previous=task)
        assignee_ids = None
        if {"responsible_id", "responsible_ids"} & data.keys():
            assignee_ids = requested_assignees(data)
            validate_assignees(project, assignee_ids, task.state_code,
                               "responsible_ids" if "responsible_ids" in data else "responsible_id")
            task.responsible_id = primary_assignee(assignee_ids, task)
        if "estado" in data or "estado_id" in data or "state_code" in data:
            estado_id = data.get("estado_id") or (data["estado"].pk if data.get("estado") is not None else None)
            estado = resolve_project_estado(project, estado_id=estado_id, state_code=data.get("state_code"))
            if estado is None:
                raise ValidationError({"estado_id": "El estado no pertenece a este proyecto."})
            old_category = task.estado.categoria if task.estado_id and task.estado is not None else None
            task.estado = estado
            task.state_code = category_to_state_code(estado.categoria)
            if estado.categoria == ProyectoEstado.Categoria.CERRADO:
                task.progress = 100
            elif estado.categoria == ProyectoEstado.Categoria.NO_INICIADO or old_category == ProyectoEstado.Categoria.CERRADO:
                task.progress = 0
        for field in ("name", "description", "priority", "estimated_minutes"):
            if field in data:
                setattr(task, field, data[field])
        for field in calendar_changes:
            setattr(task, field, getattr(candidate, field))
        task.updated_at = timezone.now()
        task.save(update_fields=[*calendar_changes, "updated_at"] if dates_only else None)
        if assignee_ids is not None:
            save_assignees(task, assignee_ids)
        save_labels(task, data)
        if before is not None:
            record_changes(task, before, activity_values(task))
        if intent:
            task.refresh_from_db(fields=[*SCHEDULE_FIELDS, "updated_at"])
            finish_calendar_edit(task, intent)
    return task


def has_supervision(user, project):
    return supervises_project(user, project)


def _task_tree_levels(project, task_id):
    levels = [[task_id]]
    seen = {task_id}
    current = [task_id]
    while current:
        children = [
            pk
            for pk in Task.objects.filter(project=project, parent_id__in=current).values_list("pk", flat=True)
            if pk not in seen
        ]
        if not children:
            break
        levels.append(children)
        seen.update(children)
        current = children
    return levels


def delete_task(user, project_id, task_id):
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        require_task_deletion(user, project)
        editable_project(project)
        task = Task.objects.filter(project=project, pk=task_id, archived=False).first()
        if task is None:
            raise NotFound("Tarea no disponible")
        archive_tree(project, task)


def archive_tree(project, task, *, reversible=False):
    ids = [pk for level in _task_tree_levels(project, task.pk) for pk in level]
    relations = TaskRelation.objects.filter(project=project).filter(
        models.Q(left_task_id__in=ids) | models.Q(right_task_id__in=ids)
    )
    dependencies = TaskDependency.objects.filter(project=project).filter(
        models.Q(predecessor_id__in=ids) | models.Q(successor_id__in=ids)
    )
    if reversible:
        links = list(relations.select_for_update().values("id", "left_task_id", "right_task_id", "name", "name_key"))
        edges = list(dependencies.select_for_update().values("predecessor_id", "successor_id", "dependency_type"))
    relations.delete()
    dependencies.delete()
    Task.objects.filter(project=project, pk__in=ids).update(archived=True, updated_at=timezone.now())
    if reversible:
        involved = set(ids)
        if task.parent_id:
            involved.add(task.parent_id)
        for link in links:
            involved.update((link["left_task_id"], link["right_task_id"]))
        for edge in edges:
            involved.update((edge["predecessor_id"], edge["successor_id"]))
        return {
            "ids": ids, "relations": links, "dependencies": edges,
            "versions": _tree_versions(project, involved),
        }


def _tree_versions(project, ids):
    rows = Task.all_objects.select_for_update().filter(project=project, pk__in=ids)
    return {str(row.pk): row.quick_revision for row in rows}


def restore_tree(project, snapshot):
    versions = snapshot["versions"]
    if _tree_versions(project, versions.keys()) != versions:
        raise ValidationError("El árbol o una tarea vinculada cambió después de la eliminación.")
    dependencies = snapshot["dependencies"]
    if dependencies:
        edges = list(TaskDependency.objects.filter(project=project).values_list("predecessor_id", "successor_id"))
        for edge in dependencies:
            pair = (edge["predecessor_id"], edge["successor_id"])
            if dependency_would_cycle(edges, *pair):
                raise ValidationError("Restaurar las dependencias generaría un ciclo.")
            edges.append(pair)
    ids = snapshot["ids"]
    restored = Task.all_objects.filter(project=project, pk__in=ids, archived=True).update(
        archived=False, updated_at=timezone.now(),
    )
    if restored != len(ids):
        raise ValidationError("No se puede restaurar el árbol completo.")
    TaskRelation.objects.bulk_create([TaskRelation(project=project, **link) for link in snapshot["relations"]])
    for legacy in (False, True):
        batch = [TaskDependency(project=project, **edge) for edge in dependencies
                 if (edge["dependency_type"] is None) == legacy]
        if batch:
            with restoring_legacy(legacy):
                TaskDependency.objects.bulk_create(batch)


def transition_context(user, project, definitions=None, rules=None, legacy=None, supervision=None, *, preview=False):
    from .statuses import configured_states
    rows = list(Task.objects.filter(project=project, archived=False).values("id", "parent_id", "state_code", "estado_id", "responsible_id"))
    tasks = {row["id"]: row for row in rows}
    children, incoming, outgoing = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in rows:
        children[row["parent_id"]].append(row)
    for predecessor, successor in TaskDependency.objects.filter(project=project).values_list("predecessor_id", "successor_id"):
        incoming[successor].append(predecessor)
        outgoing[predecessor].append(successor)
    blocked_deliverables = set()
    if preview and connection.vendor == "mysql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT v.actividad_id FROM v_estado_entregable v JOIN actividad a ON a.id=v.actividad_id WHERE a.proyecto_id=%s AND v.obligatorio=1 AND v.estado_revision<>'APROBADO'", [project.pk])
            blocked_deliverables = {row[0] for row in cursor.fetchall()}
    return {
        "tasks": tasks,
        "children": children,
        "incoming": incoming,
        "outgoing": outgoing,
        "states": {item["code"] for item in (definitions if definitions is not None else configured_states(project))},
        "rules": rules if rules is not None else definition_rules(project),
        "legacy": legacy if legacy is not None else {(item["source"], item["target"]): item for item in TaskTransition.objects.values("source", "target", "reason_required", "supervision_required")},
        "supervision": has_supervision(user, project) if supervision is None else supervision,
        "blocked_deliverables": blocked_deliverables,
        "preview": preview,
    }


def validate_transition(user, project, task, target, reason, context=None, *, direct=False):
    editable_project(project)
    if resolve_project_estado(project, state_code=target) is None:
        raise ValidationError({"estado_id": "El estado no está habilitado en este proyecto."})


def apply_state_change(project, task, target, reason, nested=False, before=None, *, direct=False, estado=None):
    if before is None and connection.vendor != "mysql":
        before = activity_values(task)
    if estado is None:
        estado = resolve_project_estado(project, state_code=target)
    if estado is None:
        raise ValidationError({"estado_id": "El estado no pertenece a este proyecto."})
    canonical_code = category_to_state_code(estado.categoria)
    old_category = task.estado.categoria if task.estado_id and task.estado is not None else None
    task.estado = estado
    task.state_code = canonical_code
    if estado.categoria == ProyectoEstado.Categoria.CERRADO:
        task.progress = 100
    elif estado.categoria == ProyectoEstado.Categoria.NO_INICIADO or old_category == ProyectoEstado.Categoria.CERRADO:
        task.progress = 0
    task.updated_at = timezone.now()
    task.save(update_fields=["estado", "state_code", "progress", "updated_at"])
    record_state_change(task, before)


def change_task_state(user, project_id, task_id, data):
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        task = task_for_user(user, project, task_id, lock=True)
        require_task_permission(user, project, task, "worker_state")
        estado_id = data.get("estado_id") or (data["estado"].pk if data.get("estado") is not None else None)
        estado = resolve_project_estado(project, estado_id=estado_id, state_code=data.get("state_code"))
        if estado is None:
            raise ValidationError({"estado_id": "El estado no pertenece a este proyecto."})
        if task.estado_id != estado.pk or task.state_code != category_to_state_code(estado.categoria):
            apply_state_change(project, task, estado.nombre, data.get("reason", ""), estado=estado)
    return task


def dependency_would_cycle(edges, predecessor, successor):
    neighbors = {}
    for source, target in edges:
        neighbors.setdefault(source, []).append(target)
    visited = set()
    pending = [successor]
    while pending:
        node = pending.pop()
        if node == predecessor:
            return True
        if node not in visited:
            visited.add(node)
            pending.extend(neighbors.get(node, []))
    return False


def manage_dependency(user, project_id, task_id, predecessor_id, remove=False, dependency_type=None, *, replace=False, expected_type=None, undo_token=None):
    require_admin(user)
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        successor = task_for_user(user, project, task_id)
        predecessor = task_for_user(user, project, predecessor_id)
        if successor.pk == predecessor.pk:
            raise ValidationError({"detail": "Usa dos tareas diferentes del mismo proyecto."})
        if undo_token:
            dependency_type = read_undo(undo_token, user, project_id, predecessor_id, task_id)
        queryset = TaskDependency.objects.filter(project=project, predecessor=predecessor, successor=successor)
        previous_edge = queryset.first()
        previous_type = previous_edge.dependency_type if previous_edge else None
        if remove:
            if previous_edge is None:
                raise NotFound("Dependencia no disponible.")
            queryset.delete()
        else:
            from .calendar import CalendarConflict
            if dependency_type not in ("FS", "SS", "FF", "SF") and not (undo_token and dependency_type is None):
                raise ValidationError({"dependency_type": "Selecciona un tipo explícito: FS, SS, FF o SF."})
            if replace:
                if previous_edge is None:
                    raise NotFound("Dependencia no disponible.")
                if previous_type != expected_type:
                    raise CalendarConflict("dependency_revision_conflict", "El tipo de dependencia cambió; consulta la relación antes de convertirla.")
            elif previous_edge is not None:
                raise ValidationError({"detail": "La dependencia ya existe; conviértela explícitamente para cambiar su tipo."})
            edges = TaskDependency.objects.filter(project=project).values_list("predecessor_id", "successor_id")
            if dependency_would_cycle(edges, predecessor.pk, successor.pk):
                raise ValidationError({"detail": "La dependencia generaría un ciclo."})
            if replace:
                queryset.update(dependency_type=dependency_type)
            else:
                with restoring_legacy(bool(undo_token) and dependency_type is None):
                    TaskDependency.objects.create(project=project, predecessor=predecessor, successor=successor, dependency_type=dependency_type)
        Task.objects.filter(pk__in=[predecessor.pk, successor.pk]).update(updated_at=timezone.now())
        if remove:
            dependency_type = previous_type
        action = "dependency_removed" if remove else "dependency_changed" if replace else "dependency_added"
        record_activity(successor, action, old={"type": previous_type} if replace or remove else None, new={"direction": "blocked_by", "id": predecessor.pk, "name": predecessor.name, "type": dependency_type}, related_task_id=predecessor.pk)
        record_activity(predecessor, action, old={"type": previous_type} if replace or remove else None, new={"direction": "blocks", "id": successor.pk, "name": successor.name, "type": dependency_type}, related_task_id=successor.pk)

    return previous_type if remove else dependency_type
