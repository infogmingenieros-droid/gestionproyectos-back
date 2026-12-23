from collections import defaultdict
from django.db.models import Q

from ..models import CLOSED_PROJECT_STATES, ProjectMember, TaskActivity, TaskAssignee, TaskDependency, TaskLabel
from .project_statuses import estados_for_project, status_configuration_item, status_payload
from .scheduling import dependency_contract, schedule_value


def task_snapshots(tasks, project, user, *, with_order=True):
    from .ordering import order_context

    tasks = list(tasks)
    if not tasks:
        return []
    positions, move_revision = order_context(project)
    if with_order:
        tasks.sort(key=lambda task: (positions.get(task.pk) is None, positions.get(task.pk, 0), task.pk))
    admin = user.global_role == "ADMINISTRADOR"
    terminal = project.state_code in CLOSED_PROJECT_STATES
    manageable = admin and not terminal
    membership = (
        None
        if admin
        else (
            ProjectMember.objects.filter(project=project, worker_id=user.pk, active=True)
            .values("project_role", "worker__active")
            .first()
        )
    )
    member = membership is not None
    supervises = bool(
        admin
        or (
            member
            and membership["worker__active"]
            and membership["project_role"] in ("RESPONSABLE", "REVISOR")
        )
    )
    can_create = bool(
        not terminal
        and (
            admin
            or (
                user.global_role == "TRABAJADOR"
                and (project.worker_create or supervises)
                and member
                and membership["worker__active"]
            )
        )
    )
    estado_rows = estados_for_project(project)
    estados_by_id = {state.pk: state for state in estado_rows}
    metadata_by_id = {state.pk: status_configuration_item(state) for state in estado_rows}
    all_target_ids = [str(state.pk) for state in estado_rows]
    labels = defaultdict(list)
    assignees = defaultdict(dict)
    for task in tasks:
        if task.responsible_id is not None:
            assignees[task.pk][task.responsible_id] = {
                "id": task.responsible_id,
                "name": f"{task.responsible.first_names} {task.responsible.last_names}",
            }
    for assignment in TaskAssignee.objects.filter(task__in=tasks).select_related("worker"):
        assignees[assignment.task_id][assignment.worker_id] = {
            "id": assignment.worker_id,
            "name": f"{assignment.worker.first_names} {assignment.worker.last_names}",
        }
    for label in TaskLabel.objects.filter(task__in=tasks).values(
        "task_id", "id", "requirement_id", "name", "kind", "specialty_id", "specialty__name"
    ):
        specialty_name = label.pop("specialty__name")
        if specialty_name is not None:
            label["name"] = specialty_name
        labels[label.pop("task_id")].append(label)
    dependencies = TaskDependency.objects.filter(successor__in=tasks)
    if not admin:
        dependencies = dependencies.filter(
            Q(predecessor__responsible_id=user.pk)
            | Q(predecessor_id__in=TaskAssignee.objects.filter(worker_id=user.pk).values("task_id"))
        )
    dependencies_by_task = defaultdict(list)
    links_by_task = defaultdict(list)
    for edge in dependencies:
        dependencies_by_task[edge.successor_id].append(edge.predecessor_id)
        links_by_task[edge.successor_id].append(dependency_contract(edge))
    creators = {}
    creation_events = (
        TaskActivity.objects.filter(project=project, task__in=tasks, action="created")
        .order_by("task_id", "id")
        .values_list("task_id", "actor_name")
    )
    for task_id, actor_name in creation_events:
        creators.setdefault(task_id, actor_name.strip() or None)

    snapshots = []
    for task in tasks:
        estado = estados_by_id.get(task.estado_id)
        metadata = metadata_by_id.get(task.estado_id, {})
        current_key = str(task.estado_id) if task.estado_id is not None else task.state_code
        transitions = [
            {"target": target_id, "reason_required": False}
            for target_id in all_target_ids
            if target_id != current_key
        ]
        snapshot = task_snapshot_from_context(
            task,
            user,
            labels[task.pk],
            dependencies_by_task[task.pk],
            transitions,
            admin=admin,
            terminal=terminal,
            manageable=manageable,
            member=member,
            supervises=supervises,
            worker_edit=project.worker_edit,
            worker_state=project.worker_state,
            can_create=can_create,
            assignees=list(sorted(assignees[task.pk].values(), key=lambda worker: worker["id"])),
            estado=estado,
            metadata=metadata,
        )
        snapshot["created_by_name"] = creators.get(snapshot["id"])
        snapshot["dependency_links"] = links_by_task[snapshot["id"]]
        snapshot["move_revision"] = move_revision
        snapshot["manual_position"] = str(positions[snapshot["id"]]) if snapshot["id"] in positions else None
        snapshot["move_targets"] = (
            [target_id for target_id in all_target_ids if target_id != current_key]
            if snapshot["permissions"]["state"]
            else []
        )
        snapshots.append(snapshot)
    return snapshots


def task_snapshot_from_context(
    task, user, labels, dependencies, transitions, *, admin, terminal, manageable,
    member, supervises, worker_edit, worker_state, can_create, assignees, estado, metadata,
):
    assigned = any(worker["id"] == user.pk for worker in assignees)
    can_edit = not terminal and (supervises or (assigned and member and worker_edit))
    can_state = not terminal and (supervises or (assigned and member and worker_state))
    estado_data = status_payload(estado) if estado is not None else None
    tema = (
        {"id": estado.pk, "color": estado.color, "icono": estado.icono}
        if estado is not None
        else metadata.get("tema")
    )
    category = estado.categoria if estado is not None else metadata.get("category")
    return {
        "id": task.pk,
        "parent_id": task.parent_id,
        "name": task.name,
        "description": task.description or "",
        "estado_id": task.estado_id,
        "estado": estado_data,
        "state_code": task.state_code,
        "state_name": estado.nombre if estado is not None else task.state_code,
        "state_category": category,
        "state_tema_id": estado.pk if estado is not None else metadata.get("tema_id"),
        "state_tema": tema,
        "state_color": tema.get("color") if isinstance(tema, dict) else None,
        "priority": task.priority,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "quick_revision": task.quick_revision,
        "start_date": task.start_date,
        "due_date": task.due_date,
        "calendar_revision": str(task.calendar_revision),
        "schedule": schedule_value(task),
        "estimated_minutes": task.estimated_minutes,
        "responsible_id": task.responsible_id,
        "responsible_name": f"{task.responsible.first_names} {task.responsible.last_names}"
        if task.responsible_id
        else None,
        "labels": labels,
        "assignees": assignees,
        "dependencies": dependencies,
        "transitions": transitions if can_state else [],
        "permissions": {
            "edit": can_edit,
            "state": can_state,
            "assign": not terminal and supervises,
            "create_child": can_create and (supervises or assigned) and category not in ("CERRADO", "done", "closed"),
            "dependencies": manageable,
            "relations": manageable,
            "delete": not terminal and (admin or member),
        },
    }


def task_snapshot(task, project, user):
    return task_snapshots([task], project, user)[0]
