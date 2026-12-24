import unittest
from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from ..models import ProyectoEstado, Task, TaskActivity, TaskAssignee, TaskDependency
from ..services.scheduling import CALENDAR_ZONE
from . import test_performance as fixtures


class DashboardTests(unittest.TestCase):
    base = fixtures.PerformanceRegressionTests
    tables = base.tables
    setUpClass = classmethod(base.setUpClass.__func__)
    tearDownClass = classmethod(base.tearDownClass.__func__)
    setUp = base.setUp
    tearDown = base.tearDown
    project = base.project
    get = base.get
    url = "/api/projects/dashboard/statistics/"

    def task(self, project, **fields):
        return Task.objects.create(project=project, name="Ensayo", **{"state_code": "PENDIENTE", **fields})

    def dashboard(self, params="", role="admin"):
        response, count = self.get(self.url + params, role)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json(), count

    def test_permissions_filters_and_multiple_assignments(self):
        p = self.project(state_code="EN_CURSO")
        primary, other = self.fixture.worker.worker, self.fixture.outsider.worker
        parent = self.task(p, responsible=primary, progress=20)
        child = self.task(p, parent=parent, progress=40)
        TaskAssignee.objects.create(task=child, worker=primary)
        TaskAssignee.objects.create(task=parent, worker=primary)
        TaskAssignee.objects.create(task=parent, worker=other)
        hidden = self.task(p, state_code="BLOQUEADA")
        TaskDependency.objects.create(project=p, predecessor=hidden, successor=child, dependency_type="FS")
        self.task(self.project(1, archived=True), responsible=primary)
        self.task(self.project(2, state_code="CANCELADO"), responsible=primary)
        self.task(p, archived=True, responsible=primary)
        data, _ = self.dashboard()
        self.assertEqual(data["kpis"]["active_projects"], 1)
        self.assertEqual(data["kpis"]["progress_percent"], 20)
        self.assertEqual(data["kpis"]["pending_tasks"], 3)
        self.assertEqual(data["kpis"]["blocked_tasks"], 1)
        self.assertEqual(data["workload"]["areas"][0]["count"], 3)
        self.assertEqual([x["count"] for x in data["workload"]["responsibles"]], [2, 1])
        self.assertEqual(data["attention"]["blocked_or_conditioned"]["total"], 2)
        self.assertEqual(data["attention"]["unassigned"]["total"], 1)
        self.assertEqual(data["attention"]["unscheduled"]["total"], 3)
        mine, _ = self.dashboard(role="worker")
        self.assertEqual(mine["kpis"]["pending_tasks"], 2)
        self.assertEqual(mine["attention"]["blocked_or_conditioned"]["total"], 0)
        self.assertEqual(mine["kpis"]["progress_percent"], 30)
        filtered, _ = self.dashboard(f"?project_id={p.pk}&area_id={p.area_id}&responsible_id={other.pk}", "worker")
        self.assertEqual(filtered["kpis"]["pending_tasks"], 1)
        self.assertEqual(filtered["attention"]["unscheduled"]["items"][0]["id"], parent.pk)
        for params, role in [("", "outsider"), (f"?area_id={other.area_id}", "admin"), ("?project_id=999999", "worker")]:
            empty, _ = self.dashboard(params, role)
            self.assertEqual(empty["projects"], [])
            self.assertIsNone(empty["kpis"]["progress_percent"])
            self.assertIsNone(empty["deadlines"]["percent"])
        self.assertIn(self.client.get(self.url).status_code, (401, 403))

    def test_evidence_precision_custom_status_and_individual_overview(self):
        today = self.fixture.today
        day = today - timedelta(days=2)
        stamp = datetime.combine(day, time(23, 50), CALENDAR_ZONE)
        p = self.project()
        ProyectoEstado.objects.create(project=p, nombre="Entregado", categoria="CERRADO", color="#16a34a", icono="check", orden=3)
        for clock in (time(23, 50), time(23, 49), time.min):
            self.task(p, state_code="S_DONE", actual_finished_at=stamp, due_date=day,
                      calendar_precision="hour", due_time=clock, created_at=stamp)
        self.task(p, state_code="S_DONE", actual_finished_at=stamp, due_date=day, calendar_precision=None)
        self.task(p, state_code="S_DONE", actual_finished_at=stamp)
        self.task(p, state_code="S_DONE", updated_at=stamp)
        self.task(p, state_code="CANCELADA", updated_at=stamp)
        self.task(p, due_date=day, start_date=day)
        self.task(p, due_date=today + timedelta(days=2))
        data, _ = self.dashboard(f"?start={day}&end={day}")
        self.assertEqual(data["timeline"], [{"date": str(day), "created": 3, "completed": 5}])
        self.assertEqual(data["deadlines"], {"assessed": 3, "on_time": 2, "percent": 66.67,
                                             "without_deadline": 1, "uncertain_precision": 1,
                                             "without_finish_evidence": 1})
        self.assertIn({"code": "S_DONE", "name": "Entregado", "count": 6}, data["states"])
        self.assertEqual(data["kpis"]["overdue_tasks"], 1)
        self.assertEqual(data["attention"]["upcoming"]["total"], 1)
        later, _ = self.dashboard(f"?start={today}&end={today}")
        self.assertEqual(later["kpis"], data["kpis"])
        self.assertIsNone(later["deadlines"]["percent"])
        response, _ = self.get(f"/api/projects/{p.pk}/charts/")
        self.assertEqual(response.status_code, 200, response.content)
        timeline = response.json()["tables"]["timeline"]
        self.assertEqual([(r["date"], r["completed"]) for r in timeline if r["completed"]], [(str(day), 5)])

    def test_portfolio_query_count_and_bounded_attention(self):
        counts = []
        for size in (1, 35):
            for i in range(len(counts), size):
                p = self.project(i, state_code="EN_CURSO")
                self.task(p)
                self.task(p)
            with CaptureQueriesContext(connection) as captured:
                data, _ = self.dashboard()
            counts.append(len(captured))
            self.assertEqual(len(data["projects"]), size)
            self.assertEqual(data["attention"]["unassigned"]["total"], 2 * size)
            self.assertEqual(len(data["attention"]["unassigned"]["items"]), min(10, 2 * size))
        self.assertEqual(*counts)
        self.assertLessEqual(counts[0], 25)

    def test_audited_reopenings_are_counted_once_per_task_per_day(self):
        day = self.fixture.today - timedelta(days=3)
        stamp = datetime.combine(day, time(23, 55), CALENDAR_ZONE)
        project = self.project()
        reopened = self.task(project)
        closed = self.task(project, state_code="COMPLETADA", actual_finished_at=stamp)
        for task, source, target in (
            (reopened, "EN_CURSO", "COMPLETADA"), (reopened, "EN_CURSO", "COMPLETADA"),
            (closed, "EN_CURSO", "COMPLETADA"), (reopened, "COMPLETADA", "EN_CURSO"),
            (reopened, "EN_CURSO", "CANCELADA"),
        ):
            TaskActivity.objects.create(project=project, task=task, action="changed", actor_id=self.fixture.admin.pk,
                                        actor_name="Ensayo", operation_id="synthetic", field="state_code",
                                        old_value={"code": source}, new_value={"code": target}, created_at=stamp)
        data, _ = self.dashboard(f"?start={day}&end={day}")
        self.assertEqual(data["timeline"][0]["completed"], 2)
        self.assertEqual(data["deadlines"]["without_deadline"], 1)

    def test_dependency_endpoints_and_empty_project(self):
        project = self.project()
        empty = self.project(1, state_code="EN_CURSO")
        start = datetime.combine(self.fixture.today, time(10), CALENDAR_ZONE)
        predecessor = self.task(project, state_code="EN_CURSO", actual_started_at=start)
        expected = []
        for kind in ("FS", "SS", "FF", "SF", None):
            successor = self.task(project)
            TaskDependency.objects.create(project=project, predecessor=predecessor, successor=successor,
                                          dependency_type=kind)
            if kind in ("FS", "FF"):
                expected.append(successor.pk)
        data, _ = self.dashboard()
        self.assertCountEqual([r["id"] for r in data["attention"]["blocked_or_conditioned"]["items"]], expected)
        entry = next(p for p in data["projects"] if p["id"] == empty.pk)
        self.assertEqual(entry["task_count"], 0)
        self.assertIsNone(entry["progress_percent"])

    def test_period_and_filter_validation(self):
        for query in ("?start=2026-02-30", "?start=2027-01-01&end=2026-12-31",
                      "?start=2024-01-01&end=2025-01-01", "?responsible_id=0", "?project_id=abc"):
            self.assertEqual(self.get(self.url + query)[0].status_code, 400)

    def test_weighted_portfolio_and_local_deadline_boundary(self):
        today = self.fixture.today
        now = datetime.combine(today, time(12), CALENDAR_ZONE)
        active = self.project(state_code="EN_CURSO")
        finished = self.project(1, state_code="FINALIZADO")
        self.task(finished, progress=100, due_date=today - timedelta(days=1))
        self.task(active, state_code="CANCELADA", progress=80)
        early = self.task(active, calendar_precision="hour", due_date=today, due_time=time(11))
        later = self.task(active, calendar_precision="hour", due_date=today, due_time=time(13))
        all_day = self.task(active, calendar_precision=None, due_date=today)
        with patch("apps.projects.services.dashboard.timezone", wraps=timezone) as clock:
            clock.now.return_value = now
            data, _ = self.dashboard()
        self.assertEqual(data["kpis"]["progress_task_count"], 4)
        self.assertEqual(data["kpis"]["progress_percent"], 25)
        self.assertEqual(data["kpis"]["pending_tasks"], 3)
        self.assertEqual(data["kpis"]["overdue_tasks"], 1)
        self.assertEqual([r["id"] for r in data["attention"]["upcoming"]["items"]], [later.pk, all_day.pk])
        self.assertNotIn(early.pk, [r["id"] for r in data["attention"]["upcoming"]["items"]])
