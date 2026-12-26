from collections import Counter
from datetime import datetime, time, timedelta

from django.db import DatabaseError
from django.db.models import (
    Count,
    Exists,
    F,
    FilteredRelation,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Window,
)
from django.db.models.functions import TruncDate
from django.utils import timezone

from ..models import ProyectoEstado, Task, TaskAssignee, TaskDependency
from .access import assigned_to, visible_projects, visible_tasks
from .lifecycle import area_projects
from .scheduling import CALENDAR_ZONE
from .statuses import STANDARD_NAMES

TERMINAL_STATE_CODES = ("COMPLETADA", "CANCELADA")


def ratio(numerator, denominator):
    return round(float(numerator) / denominator, 2) if denominator else None


def closed_task_condition(prefix=""):
    closed_ids = ProyectoEstado.objects.filter(categoria=ProyectoEstado.Categoria.CERRADO).values("pk")
    estado_id = f"{prefix}estado_id"
    state_code = f"{prefix}state_code"
    return Q(**{f"{estado_id}__in": closed_ids}) | Q(
        **{f"{estado_id}__isnull": True, f"{state_code}__in": TERMINAL_STATE_CODES}
    )


def portfolio(projects, tasks):
    projects = projects.annotate(
        scoped_task=FilteredRelation("task", condition=Q(task__id__in=Subquery(tasks.values("pk")))),
    )
    contributing = ~Q(scoped_task__state_code="CANCELADA")
    rows = list(projects.values("id", "name", "effective_state", "area_id").annotate(
        task_count=Count("scoped_task"), progress_task_count=Count("scoped_task", filter=contributing),
        progress_sum=Sum("scoped_task__progress", filter=contributing),
    ).order_by("id"))
    progress_sum = 0
    progress_count = 0
    for row in rows:
        row["state_code"] = row.pop("effective_state")
        count = row["progress_task_count"]
        progress = row.pop("progress_sum") or 0
        row["progress_percent"] = ratio(progress, count)
        progress_sum += progress
        progress_count += count
    return rows, ratio(progress_sum, progress_count), progress_count


def state_distribution(tasks):
    grouped = Counter()
    for row in tasks.order_by().values("estado_id", "estado__nombre", "state_code").annotate(count=Count("id")):
        code = row["state_code"]
        name = row["estado__nombre"] or STANDARD_NAMES.get(code, code)
        grouped[str(row["estado_id"] or code), name] += row["count"]
    return [{"code": code, "name": name, "count": count}
            for (code, name), count in sorted(grouped.items())]


def workload(tasks):
    areas = list(tasks.values("project__area_id", "project__area__name").annotate(count=Count("id"))
                 .order_by("-count", "project__area_id"))
    people = Counter()
    primary = tasks.exclude(responsible_id=None).values_list(
        "responsible_id", "responsible__first_names", "responsible__last_names"
    ).annotate(count=Count("id"))
    extra = TaskAssignee.objects.filter(task_id__in=tasks.values("pk")).filter(
        Q(task__responsible_id=None) | ~Q(worker_id=F("task__responsible_id"))
    ).values_list("worker_id", "worker__first_names", "worker__last_names").annotate(count=Count("id"))
    for worker, first, last, count in primary.order_by().union(extra.order_by(), all=True):
        people[worker, f"{first} {last}".strip()] += count
    return {
        "areas": [{"id": a["project__area_id"], "name": a["project__area__name"], "count": a["count"]}
                  for a in areas],
        "responsibles": [{"id": worker, "name": name, "count": count}
                         for (worker, name), count in sorted(people.items(), key=lambda p: (-p[1], p[0]))],
    }


def attention_list(tasks):
    rows = list(tasks.annotate(total=Window(Count("id"))).order_by(
        F("due_date").asc(nulls_last=True), "id"
    ).values("id", "name", "project_id", "due_date", "total")[:10])
    total = rows[0]["total"] if rows else 0
    for row in rows:
        del row["total"]
    return {"total": total, "items": rows}


def operational(tasks, permitted, now):
    today = now.date()
    overdue = Q(due_date__lt=today)
    edges = TaskDependency.objects.filter(
        successor_id=OuterRef("pk"), project_id=OuterRef("project_id"),
        predecessor_id__in=permitted.values("pk"),
    ).exclude(closed_task_condition("predecessor__") & ~Q(predecessor__state_code="CANCELADA"))
    summary = tasks.aggregate(pending_tasks=Count("id"), overdue_tasks=Count("id", filter=overdue),
                              blocked_tasks=Count("id", filter=Q(state_code="BLOQUEADA")))
    assigned = TaskAssignee.objects.filter(task_id=OuterRef("pk"))
    return summary, {
        "upcoming": attention_list(tasks.filter(due_date__range=(today, today + timedelta(days=6)))),
        "blocked_or_conditioned": attention_list(tasks.filter(Q(state_code="BLOQUEADA") | Exists(edges))),
        "unassigned": attention_list(tasks.filter(~Exists(assigned), responsible_id=None)),
        "unscheduled": attention_list(tasks.filter(start_date=None, due_date=None)),
    }


def history(tasks, completed, start, end):
    lower = datetime.combine(start, time.min, CALENDAR_ZONE)
    upper = datetime.combine(end + timedelta(days=1), time.min, CALENDAR_ZONE)
    created = dict(tasks.filter(created_at__gte=lower, created_at__lt=upper)
                   .values_list(TruncDate("created_at", tzinfo=CALENDAR_ZONE)).annotate(count=Count("id")))
    # Without a real-finish column the last update stands in as completion evidence.
    finishes = completed.filter(
        Q(updated_at__gte=lower, updated_at__lt=upper) | Q(updated_at__isnull=True)
    ).annotate(
        day=TruncDate("updated_at", tzinfo=CALENDAR_ZONE),
    )
    uncertain = Q(due_date=F("day"))
    known = Q(due_date__isnull=False) & ~uncertain
    on_time = Q(day__lt=F("due_date"))
    daily = finishes.values("day").annotate(
        count=Count("id"), measured=Count("id", filter=known), on_time=Count("id", filter=known & on_time),
        uncertain=Count("id", filter=uncertain), missing=Count("id", filter=Q(updated_at__isnull=True)),
    )
    measured = punctual = uncertain_count = 0
    finished_count = missing = 0
    recorded = {}
    for row in daily:
        if row["day"] is None and row["missing"] == row["count"]:
            missing = row["missing"]
            continue
        recorded[row["day"]] = recorded.get(row["day"], 0) + row["count"]
        finished_count += row["count"]
        measured += row["measured"]
        punctual += row["on_time"]
        uncertain_count += row["uncertain"]
    if None in created or None in recorded:
        raise DatabaseError("MySQL no pudo convertir los eventos a la zona horaria del calendario.")
    timeline = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        timeline.append({"date": day, "created": created.get(day, 0), "completed": recorded.get(day, 0)})
    return timeline, {
        "assessed": measured, "on_time": punctual, "percent": ratio(punctual * 100, measured),
        "without_deadline": finished_count - measured - uncertain_count,
        "uncertain_precision": uncertain_count,
        "without_finish_evidence": missing,
    }


def scope(user, params):
    # A visible task already establishes that its project has started. Only
    # the portfolio also includes empty projects and needs publication checks.
    projects = visible_projects(user).exclude(state_code__in=("INCONCLUSO", "PUBLICADO"))
    for field in ("project_id", "area_id"):
        if field in params:
            projects = projects.filter(**{"pk" if field == "project_id" else field: params[field]})
    permitted = visible_tasks(user, Task.objects.filter(project_id__in=projects.values("pk")))
    tasks = permitted
    if "responsible_id" in params:
        tasks = assigned_to(tasks, params["responsible_id"])
        projects = projects.filter(pk__in=tasks.values("project_id"))
    return projects, permitted, tasks


def pending(tasks):
    return tasks.exclude(closed_task_condition()).exclude(project__state_code="COMPLETADO")


def responsible_options(tasks):
    primary = tasks.exclude(responsible_id=None).order_by().values_list(
        "responsible_id", "responsible__first_names", "responsible__last_names"
    )
    extra = TaskAssignee.objects.filter(task_id__in=tasks.values("pk")).order_by().values_list(
        "worker_id", "worker__first_names", "worker__last_names"
    )
    options = [{"id": pk, "name": f"{first} {last}".strip()} for pk, first, last in primary.union(extra)]
    return sorted(options, key=lambda item: (item["name"].casefold(), item["id"]))


def dashboard_tasks(user, params):
    _, _, tasks = scope(user, params)
    kind = params["kind"]
    if kind == "state":
        codes = params["codes"]
        ids = [int(code) for code in codes if code.isdecimal()]
        tasks = tasks.filter(Q(estado_id__in=ids) | Q(estado_id=None, state_code__in=codes))
    else:
        tasks = pending(tasks)
        if kind == "overdue":
            tasks = tasks.filter(due_date__lt=timezone.localdate(timezone=CALENDAR_ZONE))
        elif kind == "blocked":
            tasks = tasks.filter(state_code="BLOQUEADA")
        elif kind == "person":
            tasks = assigned_to(tasks, params["person_id"])
    offset = (params["page"] - 1) * 20
    rows = list(tasks.order_by(F("due_date").asc(nulls_last=True), "pk").values(
        "id", "name", "project_id", "due_date"
    )[offset:offset + 21])
    return {"items": rows[:20], "has_next": len(rows) > 20}


def dashboard_statistics(user, params):
    now = timezone.localtime(timezone.now(), CALENDAR_ZONE)
    projects, permitted, tasks = scope(user, params)
    open_tasks = pending(tasks)
    completed = tasks.filter(closed_task_condition()).exclude(state_code="CANCELADA")
    project_rows, progress, progress_count = portfolio(area_projects(projects), tasks)
    kpis, attention = operational(open_tasks, permitted, now)
    timeline, deadlines = history(tasks, completed, params["start"], params["end"])
    return {
        "as_of": now, "start": params["start"], "end": params["end"],
        "kpis": {**kpis, "active_projects": sum(p["state_code"] == "EN_CURSO" for p in project_rows),
                 "progress_percent": progress, "progress_task_count": progress_count},
        "timeline": timeline, "states": state_distribution(tasks), "projects": project_rows,
        "responsibles": responsible_options(permitted),
        "workload": workload(open_tasks), "deadlines": deadlines, "attention": attention,
    }
