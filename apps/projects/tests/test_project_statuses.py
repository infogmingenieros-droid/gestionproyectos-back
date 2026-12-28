import json
import os
import unittest
from datetime import timedelta

from django.db import connection
from django.test import Client
from django.utils import timezone

from apps.authentication.models import AuthToken
from apps.authentication.tokens import issue_access
from apps.organization.models import Area, Specialty
from apps.publications.models import ProjectPublication, PublicationAssignment
from apps.projects.models import (
    Project,
    ProjectFavorite,
    ProjectMember,
    ProjectRequirement,
    ProjectTeam,
    ProyectoEstado,
    RelationOption,
    Task,
    TaskActivity,
    TaskAssignee,
    TaskCalendarIntent,
    TaskDependency,
    TaskLabel,
    TaskOrder,
    TaskRelation,
)
from apps.teams.models import Team, TeamMember
from apps.workers.models import Worker, WorkerArea


class ProjectApiFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("AUTH_TEST_SQLITE") != "1" or connection.vendor != "sqlite":
            raise unittest.SkipTest("Tests require isolated SQLite mode")
        cls.tables = [
            Area,
            Specialty,
            Worker,
            WorkerArea,
            Team,
            TeamMember,
            AuthToken,
            Project,
            PublicationAssignment,
            ProjectPublication,
            ProjectFavorite,
            ProjectMember,
            ProjectRequirement,
            ProyectoEstado,
            Task,
            TaskAssignee,
            TaskDependency,
            TaskLabel,
            TaskRelation,
            RelationOption,
            TaskActivity,
            ProjectTeam,
            TaskOrder,
            TaskCalendarIntent,
        ]
        existing = set(connection.introspection.table_names())
        cls.created_tables = [model for model in cls.tables if model._meta.db_table not in existing]
        with connection.schema_editor() as editor:
            for model in cls.created_tables:
                editor.create_model(model)

    @classmethod
    def tearDownClass(cls):
        with connection.schema_editor() as editor:
            for model in reversed(cls.created_tables):
                editor.delete_model(model)

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.area = Area.objects.create(code="TEST_A", name="Ãrea A", active=True)

        self.admin = self._account("admin", "ADMINISTRADOR")
        self.worker = self._account("worker", "TRABAJADOR")
        self.tokens = {}
        self.today = timezone.localdate()

    def tearDown(self):
        with connection.cursor() as cursor:
            for model in reversed(self.tables):
                cursor.execute(f'DELETE FROM "{model._meta.db_table}"')

    def _account(self, code, role, area=None):
        worker = Worker.objects.create(
            first_names="Nombre",
            last_names=code,
            email=f"{code}@example.invalid",
            password="!",
            rol=role,
            active=True,
        )
        if role == "TRABAJADOR":
            WorkerArea.objects.create(worker=worker, area=area or self.area)
        return worker

    def _request(self, method, path, data=None, user=None):
        headers = {}
        if user:
            if user.pk not in self.tokens:
                self.tokens[user.pk] = issue_access(user, timezone.now() + timedelta(hours=1))
            headers["HTTP_AUTHORIZATION"] = f"Bearer {self.tokens[user.pk]}"
        kwargs = {"content_type": "application/json", **headers}
        if data is not None:
            kwargs["data"] = json.dumps(data)
        return getattr(self.client, method)(f"/api/projects/{path}", **kwargs)

    def _create_project(self):
        response = self._request(
            "post",
            "",
            {
                "name": "Proyecto estados",
                "area_ids": [self.area.pk],
                "mode": "assigned",
                "worker_ids": [self.worker.pk],
                "worker_contribute": True,
                "end_date": str(self.today + timedelta(days=30)),
            },
            self.admin,
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()


class ProjectStatusServiceTests(ProjectApiFixture):
    def test_exception_format_contains_required_fields(self):
        response = self._request("get", "999999/estados/", user=self.admin)
        self.assertEqual(response.status_code, 404)
        body = response.json()
        self.assertTrue({"title", "timestamp", "code"}.issubset(set(body.keys())))
        self.assertTrue(set(body.keys()).issubset({"title", "message", "timestamp", "code", "account_id", "delivery_status"}))
        self.assertEqual(body["code"], "not_found")

    def test_get_estados_has_no_side_effects_and_returns_task_counts(self):
        project = self._create_project()
        pid = project["id"]
        initial = self._request("get", f"{pid}/estados/", user=self.admin)
        self.assertEqual(initial.status_code, 200, initial.content)
        estados = initial.json()
        self.assertEqual(len(estados), 3)
        self.assertEqual([e["nombre"] for e in estados], ["Pendiente", "En proceso", "Completado"])
        self.assertTrue(all(e["task_count"] == 0 for e in estados))

        active_id = estados[1]["id"]
        created = self._request(
            "post",
            f"{pid}/tasks/",
            {
                "name": "Tarea 1",
                "estado_id": active_id,
                "priority": 3,
                "due_date": str(self.today + timedelta(days=5)),
            },
            self.admin,
        )
        self.assertEqual(created.status_code, 201, created.content)
        task_data = created.json()
        self.assertEqual(task_data["estado_id"], active_id)
        self.assertEqual(task_data["state_code"], "EN_CURSO")
        self.assertEqual(task_data["state_name"], "En proceso")

        refreshed = self._request("get", f"{pid}/estados/", user=self.admin).json()
        self.assertEqual(len(refreshed), 3)
        self.assertEqual([e["task_count"] for e in refreshed], [0, 1, 0])

        charts = self._request("get", f"{pid}/charts/", user=self.admin)
        self.assertEqual(charts.status_code, 200, charts.content)
        self.assertEqual(charts.json()["summary"]["in_progress_tasks"], 1)

    def test_cross_project_estado_id_is_rejected(self):
        p1 = self._create_project()
        p2 = self._create_project()
        p2_estado_id = p2["estados"][0]["id"]
        response = self._request(
            "post",
            f"{p1['id']}/tasks/",
            {"name": "InvÃ¡lida", "estado_id": p2_estado_id, "priority": 3},
            self.admin,
        )
        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertTrue({"title", "timestamp", "code"}.issubset(set(body.keys())))
        self.assertTrue(set(body.keys()).issubset({"title", "message", "timestamp", "code", "account_id", "delivery_status"}))
        self.assertIn("no pertenece", body.get("message", body["title"]))

    def test_name_length_and_duplicates_are_validated(self):
        project = self._create_project()
        pid = project["id"]
        too_long = self._request(
            "post",
            f"{pid}/estados/",
            {"nombre": "A" * 61, "categoria": "ACTIVO"},
            self.admin,
        )
        self.assertEqual(too_long.status_code, 400)
        duplicate = self._request(
            "post",
            f"{pid}/estados/",
            {"nombre": "pendiente", "categoria": "NO_INICIADO"},
            self.admin,
        )
        self.assertEqual(duplicate.status_code, 400)

    def test_worker_cannot_mutate_estados_or_create_active_task(self):
        project = self._create_project()
        pid = project["id"]
        estados = project["estados"]
        self.assertEqual(
            self._request("post", f"{pid}/estados/", {"nombre": "Extra", "categoria": "ACTIVO"}, self.worker).status_code,
            403,
        )
        self.assertEqual(
            self._request("patch", f"estados/{estados[0]['id']}/", {"nombre": "Cambio"}, self.worker).status_code,
            403,
        )
        self.assertEqual(
            self._request("delete", f"estados/{estados[0]['id']}/", user=self.worker).status_code,
            403,
        )
        denied_task = self._request(
            "post",
            f"{pid}/tasks/",
            {"name": "No permitido", "estado_id": estados[1]["id"], "priority": 3},
            self.worker,
        )
        self.assertEqual(denied_task.status_code, 400)
        allowed_task = self._request(
            "post",
            f"{pid}/tasks/",
            {"name": "Permitida", "estado_id": estados[0]["id"], "priority": 3},
            self.worker,
        )
        self.assertEqual(allowed_task.status_code, 201, allowed_task.content)

    def test_delete_in_use_estado_requires_replacement_and_reassigns_atomically(self):
        project = self._create_project()
        pid = project["id"]
        extra = self._request(
            "post",
            f"{pid}/estados/",
            {"nombre": "En revisiÃ³n", "categoria": "ACTIVO", "color": "#6f6486", "icono": "search"},
            self.admin,
        )
        self.assertEqual(extra.status_code, 201, extra.content)
        review_id = extra.json()["id"]
        done_id = project["estados"][2]["id"]

        task_res = self._request(
            "post",
            f"{pid}/tasks/",
            {"name": "Revisar planos", "estado_id": review_id, "priority": 2},
            self.admin,
        )
        self.assertEqual(task_res.status_code, 201, task_res.content)
        task_id = task_res.json()["id"]

        blocked = self._request("delete", f"estados/{review_id}/", user=self.admin)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["code"], "status_in_use")

        removed = self._request(
            "delete",
            f"estados/{review_id}/",
            {"replacement_estado_id": done_id},
            self.admin,
        )
        self.assertEqual(removed.status_code, 204, removed.content)
        task = Task.objects.get(pk=task_id)
        self.assertEqual(task.estado_id, done_id)
        self.assertEqual(task.state_code, "COMPLETADA")
        self.assertEqual(float(task.progress), 100.0)

    def test_bulk_template_replace_requires_mapping_and_supports_rename_swap(self):
        project = self._create_project()
        pid = project["id"]
        active_id = project["estados"][1]["id"]
        task = self._request(
            "post",
            f"{pid}/tasks/",
            {"name": "Entregable", "estado_id": active_id, "priority": 2},
            self.admin,
        )
        self.assertEqual(task.status_code, 201, task.content)
        task_id = task.json()["id"]

        new_template = [
            {"client_key": "k1", "nombre": "Por hacer", "categoria": "NO_INICIADO", "color": "#6b7280", "icono": "circle-dashed", "orden": 1},
            {"client_key": "k2", "nombre": "En desarrollo", "categoria": "ACTIVO", "color": "#0284c7", "icono": "circle-half", "orden": 2},
            {"client_key": "k3", "nombre": "Terminado", "categoria": "CERRADO", "color": "#16a34a", "icono": "check", "orden": 3},
        ]
        conflict = self._request("put", f"{pid}/estados/", {"states": new_template}, self.admin)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["code"], "status_reassignment_required")

        applied = self._request(
            "put",
            f"{pid}/estados/",
            {"states": new_template, "replacements": {str(active_id): "k2"}},
            self.admin,
        )
        self.assertEqual(applied.status_code, 200, applied.content)
        saved = applied.json()
        self.assertEqual([s["nombre"] for s in saved], ["Por hacer", "En desarrollo", "Terminado"])
        dev_id = saved[1]["id"]
        moved_task = Task.objects.get(pk=task_id)
        self.assertEqual(moved_task.estado_id, dev_id)
        self.assertEqual(moved_task.state_code, "EN_CURSO")

        swapped = self._request(
            "put",
            f"{pid}/estados/",
            {
                "states": [
                    {"id": saved[0]["id"], "nombre": "Terminado", "categoria": "NO_INICIADO", "orden": 1},
                    {"id": saved[1]["id"], "nombre": "En desarrollo", "categoria": "ACTIVO", "orden": 2},
                    {"id": saved[2]["id"], "nombre": "Por hacer", "categoria": "CERRADO", "orden": 3},
                ]
            },
            self.admin,
        )
        self.assertEqual(swapped.status_code, 200, swapped.content)
        self.assertEqual([s["nombre"] for s in swapped.json()], ["Terminado", "En desarrollo", "Por hacer"])

        my_work_res = self.client.get(
            "/api/my-work/summary/",
            HTTP_AUTHORIZATION=f"Bearer {self.tokens[self.admin.pk]}",
        )
        self.assertEqual(my_work_res.status_code, 200, my_work_res.content)
        self.assertIn("counts", my_work_res.json())
        self.assertIn("not_started", my_work_res.json()["counts"])
