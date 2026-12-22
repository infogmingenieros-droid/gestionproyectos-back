from copy import copy
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Q
from rest_framework.exceptions import ValidationError

from ..models import Task, TaskDependency
from .state_categories import definition_rules


CALENDAR_ZONE = ZoneInfo("America/Lima")
TYPES = ("FS", "SS", "FF", "SF")
SCHEDULE_FIELDS = ("start_date", "due_date")


def planned_window(task):
    if task.start_date is None:
        return None, None
    start = datetime.combine(task.start_date, time(), CALENDAR_ZONE)
    if task.due_date is None:
        return start, None
    return start, datetime.combine(task.due_date + timedelta(days=1), time(), CALENDAR_ZONE)


def schedule_value(task):
    if task.start_date is None:
        return None
    return {"precision": "day", "start": task.start_date.isoformat(),
            "end": task.due_date.isoformat() if task.due_date else None, "timezone": "America/Lima"}


def parse_schedule(value):
    if value["precision"] != "day":
        raise ValidationError({"schedule": "Solo se admite precisión de día: usa fechas YYYY-MM-DD."})
    try:
        start = datetime.strptime(value["start"], "%Y-%m-%d").date()
        end = datetime.strptime(value["end"], "%Y-%m-%d").date() if value["end"] else None
    except (ValueError, TypeError):
        raise ValidationError({"schedule": "Indica fechas YYYY-MM-DD para una tarea de día completo."}) from None
    if end and end < start:
        raise ValidationError({"schedule": "El límite inclusivo no puede preceder al inicio."})
    return dict(start_date=start, due_date=end)


def calendar_candidate(task, data):
    candidate = copy(task)
    fields = parse_schedule(data["schedule"]) if "schedule" in data else {key: data[key] for key in ("start_date", "due_date") if key in data}
    for key, value in fields.items():
        setattr(candidate, key, value)
    validate_window(candidate)
    return candidate


def validate_window(task):
    if task.start_date is None and task.due_date:
        raise ValidationError({"start_date": "Define el inicio del intervalo."})
    start, end = planned_window(task)
    if end and end <= start:
        raise ValidationError({"schedule": "El fin debe ser posterior al inicio."})


def validate_family(project, task):
    start, end = planned_window(task)
    if task.parent_id:
        parent_start, parent_end = planned_window(Task.objects.get(pk=task.parent_id))
        if start and parent_start and (start < parent_start or parent_end and (start >= parent_end or end and end > parent_end)):
            raise ValidationError({"schedule": "La propuesta debe quedar dentro del calendario del padre."})
    for child in Task.objects.filter(parent_id=task.pk, archived=False) if task.pk else []:
        child_start, child_end = planned_window(child)
        if child_start and start and (child_start < start or end and (child_start >= end or child_end and child_end > end)):
            raise ValidationError({"schedule": "La propuesta dejaría subtareas fuera del calendario del padre."})


def edge_problems(predecessor, successor, kind):
    if kind is None:
        return []
    a_start, a_end = planned_window(predecessor)
    b_start, b_end = planned_window(successor)
    required_plan = a_end if kind[0] == "F" else a_start
    conditioned_plan = b_start if kind[1] == "S" else b_end
    if required_plan is None or conditioned_plan is None:
        return [{"event": "planning", "detail": f"{kind}: define los extremos requeridos antes de modificar el calendario."}]
    if conditioned_plan < required_plan:
        return [{"event": "planning", "detail": f"{kind}: el extremo condicionado no puede preceder al requisito. Ajusta las fechas o revisa el tipo de dependencia."}]
    return []


def validate_edge(predecessor, successor, kind):
    issues = edge_problems(predecessor, successor, kind)
    if issues:
        raise ValidationError({"code": "dependency_constraint", "detail": issues[0]["detail"], "restrictions": issues})


def validate_incident(task, *, previous):
    edges = TaskDependency.objects.filter(project_id=task.project_id, dependency_type__isnull=False).filter(
        Q(predecessor_id=task.pk) | Q(successor_id=task.pk)
    ).select_related("predecessor", "successor")
    for edge in edges:
        predecessor = task if edge.predecessor_id == task.pk else edge.predecessor
        successor = task if edge.successor_id == task.pk else edge.successor
        before_predecessor = previous if edge.predecessor_id == task.pk else edge.predecessor
        before_successor = previous if edge.successor_id == task.pk else edge.successor
        if not edge_problems(before_predecessor, before_successor, edge.dependency_type):
            validate_edge(predecessor, successor, edge.dependency_type)


def prepare_state_change(project, task, target, rules=None):
    rules = definition_rules(project) if rules is None else rules
    candidate = copy(task)
    candidate.state_code = target
    origin = rules.get(task.state_code, task.state_code)
    destination = rules.get(target, target)
    if destination == "COMPLETADA":
        candidate.progress = 100
    elif destination in ("PENDIENTE", "CANCELADA") or origin in ("COMPLETADA", "CANCELADA"):
        candidate.progress = 0
    return candidate


def dependency_contract(edge):
    return {"predecessor_id": edge.predecessor_id, "successor_id": edge.successor_id,
            "type": edge.dependency_type, "legacy": edge.dependency_type is None,
            "conditions": [] if edge.dependency_type is None else [{
                "required_event": "finish" if edge.dependency_type[0] == "F" else "start",
                "conditioned_event": "start" if edge.dependency_type[1] == "S" else "finish",
            }]}
