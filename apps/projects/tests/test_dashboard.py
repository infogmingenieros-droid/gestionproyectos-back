from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.organization.models import Area
from apps.workers.models import WorkerArea

from ..models import (
    Project,
    ProjectMember,
    ProyectoEstado,
    Task,
    TaskActivity,
    TaskAssignee,
    TaskDependency,
)
from ..services.scheduling import CALENDAR_ZONE
from .test_project_statuses import ProjectApiFixture


class DashboardTests(ProjectApiFixture):
    def setUp(self):
        super().setUp()
        self.outside = Area.objects.create(name="Otra", code="OTRA", active=True)
        self.outsider = self._account("other", "TRABAJADOR", self.outside)

    def project(self, index=0, **fields):
        project = Project.objects.create(name=f"Proyecto {index}", created_by=self.admin, area=self.area, **fields)
        ProjectMember.objects.create(project=project, worker=self.worker)
        return project

    def get(self, url, role="admin"):
        return self._request("get", url.removeprefix("/api/projects/"), user=getattr(self, role))

    url = "/api/projects/dashboard/statistics/"

    def task(self, project, **fields):
        return Task.objects.create(project=project, name="Ensayo", **{"state_code": "PENDIENTE", **fields})

    def dashboard(self, params="", role="admin"):
        response = self.get(self.url + params, role)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_permissions_filters_and_multiple_assignments(self):
        p = self.project(state_code="EN_CURSO")
        primary, other = self.worker, self.outsider
        parent = self.task(p, responsible=primary, progress=20)
        child = self.task(p, parent=parent, progress=40)
        TaskAssignee.objects.create(task=child, worker=primary)
        TaskAssignee.objects.create(task=parent, worker=primary)
        TaskAssignee.objects.create(task=parent, worker=other)
        hidden = self.task(p, state_code="BLOQUEADA")
        TaskDependency.objects.create(project=p, predecessor=hidden, successor=child, dependency_type="FS")
        self.task(self.project(1, archived=True), responsible=primary)
        self.task(self.project(2, state_code="INCONCLUSO"), responsible=primary)
        self.task(p, archived=True, responsible=primary)
        data = self.dashboard()
        self.assertEqual(data["kpis"]["active_projects"], 1)
        self.assertEqual(data["kpis"]["progress_percent"], 20)
        self.assertEqual(data["kpis"]["pending_tasks"], 3)
        self.assertEqual(data["kpis"]["blocked_tasks"], 1)
        self.assertEqual(data["workload"]["areas"][0]["count"], 3)
        self.assertEqual([x["count"] for x in data["workload"]["responsibles"]], [2, 1])
        self.assertEqual(data["attention"]["blocked_or_conditioned"]["total"], 2)
        self.assertEqual(data["attention"]["unassigned"]["total"], 1)
        self.assertEqual(data["attention"]["unscheduled"]["total"], 3)
        mine = self.dashboard(role="worker")
        self.assertEqual(mine["kpis"]["pending_tasks"], 2)
        self.assertEqual(mine["attention"]["blocked_or_conditioned"]["total"], 0)
        self.assertEqual(mine["kpis"]["progress_percent"], 30)
        filtered = self.dashboard(f"?project_id={p.pk}&area_id={p.area_id}&responsible_id={other.pk}", "worker")
        self.assertEqual(filtered["kpis"]["pending_tasks"], 1)
        self.assertEqual(filtered["attention"]["unscheduled"]["items"][0]["id"], parent.pk)
        for params, role in [("", "outsider"), (f"?area_id={self.outside.pk}", "admin"), ("?project_id=999999", "worker")]:
            empty = self.dashboard(params, role)
            self.assertEqual(empty["projects"], [])
            self.assertIsNone(empty["kpis"]["progress_percent"])
            self.assertIsNone(empty["deadlines"]["percent"])
        self.assertIn(self.client.get(self.url).status_code, (401, 403))

    def test_evidence_precision_custom_status_and_individual_overview(self):
        today = self.today
        day = today - timedelta(days=2)
        stamp = datetime.combine(day, time(23, 50), CALENDAR_ZONE)
        p = self.project()
        status = ProyectoEstado.objects.create(project=p, nombre="Entregado", categoria="CERRADO", color="#16a34a", icono="check", orden=3)
        for limit in (day + timedelta(days=1), day + timedelta(days=2), day - timedelta(days=1)):
            self.task(p, estado=status, updated_at=stamp, due_date=limit, created_at=stamp)
        self.task(p, estado=status, updated_at=stamp, due_date=day)
        self.task(p, estado=status, updated_at=stamp)
        self.task(p, estado=status)
        self.task(p, state_code="CANCELADA", updated_at=stamp)
        self.task(p, due_date=day, start_date=day)
        self.task(p, due_date=today + timedelta(days=2))
        data = self.dashboard(f"?start={day}&end={day}")
        self.assertEqual(data["timeline"], [{"date": str(day), "created": 3, "completed": 5}])
        self.assertEqual(data["deadlines"], {"assessed": 3, "on_time": 2, "percent": 66.67,
                                             "without_deadline": 1, "uncertain_precision": 1,
                                             "without_finish_evidence": 0})
        self.assertIn({"code": str(status.pk), "name": "Entregado", "count": 6}, data["states"])
        self.assertEqual(data["kpis"]["overdue_tasks"], 1)
        self.assertEqual(data["attention"]["upcoming"]["total"], 1)
        later = self.dashboard(f"?start={today}&end={today}")
        self.assertEqual(later["kpis"], data["kpis"])
        self.assertIsNone(later["deadlines"]["percent"])
        response = self.get(f"/api/projects/{p.pk}/charts/")
        self.assertEqual(response.status_code, 200, response.content)
        timeline = response.json()["tables"]["timeline"]
        self.assertEqual([(r["date"], r["completed"]) for r in timeline if r["completed"]], [(str(day), 5), (str(today), 1)])

    def test_portfolio_query_count_and_bounded_attention(self):
        self.dashboard()  # Warm up authentication and URL resolution before comparing scopes.
        counts = []
        for size in (1, 35):
            for i in range(len(counts), size):
                p = self.project(i, state_code="EN_CURSO")
                self.task(p)
                self.task(p)
            with CaptureQueriesContext(connection) as captured:
                data = self.dashboard()
            counts.append(len(captured))
            self.assertEqual(len(data["projects"]), size)
            self.assertEqual(data["attention"]["unassigned"]["total"], 2 * size)
            self.assertEqual(len(data["attention"]["unassigned"]["items"]), min(10, 2 * size))
        self.assertEqual(*counts)
        self.assertLessEqual(counts[0], 25)

    def test_duplicate_audit_events_do_not_inflate_current_closure_estimate(self):
        day = self.today - timedelta(days=3)
        stamp = datetime.combine(day, time(23, 55), CALENDAR_ZONE)
        project = self.project()
        reopened = self.task(project)
        closed = self.task(project, state_code="COMPLETADA", updated_at=stamp)
        for task, source, target in (
            (reopened, "EN_CURSO", "COMPLETADA"), (reopened, "EN_CURSO", "COMPLETADA"),
            (closed, "EN_CURSO", "COMPLETADA"), (reopened, "COMPLETADA", "EN_CURSO"),
            (reopened, "EN_CURSO", "CANCELADA"),
        ):
            TaskActivity.objects.create(project=project, task=task, action="changed", actor_id=self.admin.pk,
                                        actor_name="Ensayo", operation_id="synthetic", field="state_code",
                                        old_value={"code": source}, new_value={"code": target}, created_at=stamp)
        data = self.dashboard(f"?start={day}&end={day}")
        self.assertEqual(data["timeline"][0]["completed"], 1)
        self.assertEqual(data["deadlines"]["without_deadline"], 1)

    def test_dependency_endpoints_and_empty_project(self):
        project = self.project()
        empty = self.project(1, state_code="EN_CURSO")
        predecessor = self.task(project, state_code="EN_CURSO")
        expected = []
        for kind in ("FS", "SS", "FF", "SF", None):
            successor = self.task(project)
            TaskDependency.objects.create(project=project, predecessor=predecessor, successor=successor,
                                          dependency_type=kind)
            expected.append(successor.pk)
        data = self.dashboard()
        self.assertCountEqual([r["id"] for r in data["attention"]["blocked_or_conditioned"]["items"]], expected)
        entry = next(p for p in data["projects"] if p["id"] == empty.pk)
        self.assertEqual(entry["task_count"], 0)
        self.assertIsNone(entry["progress_percent"])

    def test_period_and_filter_validation(self):
        for query in ("?start=2026-02-30", "?start=2027-01-01&end=2026-12-31",
                      "?start=2024-01-01&end=2025-01-01", "?responsible_id=0", "?project_id=abc"):
            self.assertEqual(self.get(self.url + query).status_code, 400)

    def test_weighted_portfolio_and_local_deadline_boundary(self):
        today = self.today
        now = datetime.combine(today, time(12), CALENDAR_ZONE)
        active = self.project(state_code="EN_CURSO")
        finished = self.project(1, state_code="COMPLETADO")
        self.task(finished, progress=100, due_date=today - timedelta(days=1))
        self.task(active, state_code="CANCELADA", progress=80)
        early = self.task(active, due_date=today - timedelta(days=1))
        later = self.task(active, due_date=today)
        all_day = self.task(active, due_date=today)
        with patch("apps.projects.services.dashboard.timezone", wraps=timezone) as clock:
            clock.now.return_value = now
            data = self.dashboard()
        self.assertEqual(data["kpis"]["progress_task_count"], 4)
        self.assertEqual(data["kpis"]["progress_percent"], 25)
        self.assertEqual(data["kpis"]["pending_tasks"], 3)
        self.assertEqual(data["kpis"]["overdue_tasks"], 1)
        self.assertEqual([r["id"] for r in data["attention"]["upcoming"]["items"]], [later.pk, all_day.pk])
        self.assertNotIn(early.pk, [r["id"] for r in data["attention"]["upcoming"]["items"]])

    def test_detail_pagination_authorization_and_combined_filters(self):
        project = self.project()
        yesterday = self.today - timedelta(days=1)
        for _ in range(22):
            self.task(project, due_date=yesterday, responsible=self.worker)
        hidden = self.task(project, state_code="BLOQUEADA", due_date=yesterday)
        self.task(project, state_code="COMPLETADA", responsible=self.worker)
        self.task(project, archived=True)
        params = f"project_id={project.pk}&area_id={self.area.pk}&responsible_id={self.worker.pk}"
        data = self.dashboard("?" + params)
        self.assertEqual(data["kpis"]["overdue_tasks"], 22)
        self.assertEqual([x["id"] for x in data["responsibles"]], [self.worker.pk])
        url = "/api/projects/dashboard/tasks/?"
        first = self.get(url + "kind=overdue&" + params).json()
        last = self.get(url + "kind=overdue&page=2&" + params).json()
        self.assertTrue(first["has_next"])
        self.assertFalse(last["has_next"])
        self.assertEqual(len({x["id"] for x in first["items"] + last["items"]}), 22)
        self.assertEqual(self.get(url + "kind=blocked", "worker").json()["items"], [])
        self.assertEqual(self.get(url + "kind=person&person_id=" + str(self.worker.pk)).json(), first)
        self.assertEqual(self.get(url + "kind=pending", "outsider").json()["items"], [])
        self.assertEqual(self.get(url + "kind=blocked").json()["items"][0]["id"], hidden.pk)
        self.assertEqual(self.get(url + "kind=state&codes=BLOQUEADA", "worker").json()["items"], [])
        self.assertEqual(self.get(url + "kind=state&codes=COMPLETADA").json()["items"][0]["project_id"], project.pk)
        self.assertEqual(self.get(url + "kind=person").status_code, 400)
        self.assertEqual(self.get(url + "kind=state").status_code, 400)
        self.assertIn(self.client.get(url + "kind=pending").status_code, (401, 403))

    def test_dashboard_respects_area_membership_changes(self):
        project = self.project()
        self.task(project, responsible=self.worker)
        membership = WorkerArea.objects.create(worker=self.worker, area=self.outside)
        second = Project.objects.create(name="Otro", area=self.outside, created_by=self.admin)
        ProjectMember.objects.create(project=second, worker=self.worker)
        self.task(second, responsible=self.worker)
        self.assertEqual(self.dashboard(role="worker")["kpis"]["pending_tasks"], 2)
        membership.delete()
        data = self.dashboard(role="worker")
        self.assertEqual([p["id"] for p in data["projects"]], [project.pk])
        detail = self.get(f"/api/projects/dashboard/tasks/?kind=pending&project_id={second.pk}", "worker")
        self.assertEqual(detail.json()["items"], [])
