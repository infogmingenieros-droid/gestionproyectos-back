import os
import unittest

from django.db import connection
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.organization.models import Area
from apps.workers.models import Worker

from ..models import Project, ProjectFavorite, ProjectMember, ProjectTaskStatus, Task, TaskState, TaskStateDefinition, Tema
from ..services.lifecycle import set_project_lifecycle


def require_isolated_sqlite():
    if os.environ.get("AUTH_TEST_SQLITE") != "1":
        raise unittest.SkipTest("Requires explicit AUTH_TEST_SQLITE=1")
    if connection.vendor != "sqlite":
        raise unittest.SkipTest("Requires SQLite for isolated lifecycle tests")
    if connection.introspection.table_names():
        raise RuntimeError("SQLite fixture database must be empty")


def _tables():
    return [Area, Worker, Tema, Project, ProjectFavorite, ProjectMember, TaskState, TaskStateDefinition, ProjectTaskStatus, Task]


class ProjectLifecycleTests(unittest.TestCase):
    counter = 0

    @classmethod
    def setUpClass(cls):
        require_isolated_sqlite()
        cls.tables = _tables()
        with connection.schema_editor() as editor:
            for model in cls.tables:
                editor.create_model(model)
        with connection.cursor() as cursor:
            cursor.execute("CREATE TABLE prueba_entregable (proyecto_id BIGINT, obligatorio BOOLEAN, estado_revision VARCHAR(20))")
            cursor.execute("CREATE VIEW v_estado_entregable AS SELECT proyecto_id, obligatorio, estado_revision FROM prueba_entregable")

    @classmethod
    def tearDownClass(cls):
        with connection.cursor() as cursor:
            cursor.execute("DROP VIEW IF EXISTS v_estado_entregable")
            cursor.execute("DROP TABLE IF EXISTS prueba_entregable")
        with connection.schema_editor() as editor:
            for model in reversed(cls.tables):
                editor.delete_model(model)

    def setUp(self):
        type(self).counter += 1
        n = self.counter
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM prueba_entregable")
        self.area = Area.objects.create(code=f"A{n}", name=f"Area {n}", active=True)
        self.admin = Worker.objects.create(code=f"ADM{n}", area=self.area, first_names="Admin", last_names="User", email=f"admin{n}@example.test", password="!", rol="ADMINISTRADOR", active=True)
        self.worker = Worker.objects.create(code=f"WRK{n}", area=self.area, first_names="Worker", last_names="User", email=f"worker{n}@example.test", password="!", rol="TRABAJADOR", active=True)
        self.project = Project.objects.create(name=f"Proyecto {n}", area=self.area, state_code="EN_CURSO", created_by=self.admin)
        for code, terminal in (("PENDIENTE", False), ("EN_CURSO", False), ("COMPLETADA", True), ("CANCELADA", True)):
            TaskState.objects.get_or_create(code=code, defaults={"name": code, "terminal": terminal})

    def _leaf(self, state_code):
        return Task.objects.create(project=self.project, name="Tarea", state_code=state_code, responsible=self.worker, due_date=timezone.localdate())

    def test_conclusion_rejects_pending_state(self):
        self.project.state_code = "PENDIENTE"
        self.project.save(update_fields=["state_code"])
        self._leaf("COMPLETADA")
        with self.assertRaises(ValidationError):
            set_project_lifecycle(self.admin, self.project.pk, "concluded")

    def test_conclusion_rejects_open_task(self):
        self._leaf("PENDIENTE")
        with self.assertRaises(ValidationError):
            set_project_lifecycle(self.admin, self.project.pk, "concluded")

    def test_conclusion_respects_closed_definition(self):
        TaskStateDefinition.objects.create(code=f"ABIERTA{self.counter}", project=self.project, category="closed")
        self._leaf(f"ABIERTA{self.counter}")
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO prueba_entregable VALUES (%s, %s, %s)", [self.project.pk, 1, "APROBADO"])
        self.assertEqual(set_project_lifecycle(self.admin, self.project.pk, "concluded"), "concluded")
        self.project.refresh_from_db()
        self.assertEqual(self.project.state_code, "COMPLETADO")

    def test_conclusion_rejects_done_definition(self):
        TaskStateDefinition.objects.create(code=f"HECHA{self.counter}", project=self.project, category="done")
        self._leaf(f"HECHA{self.counter}")
        with self.assertRaises(ValidationError):
            set_project_lifecycle(self.admin, self.project.pk, "concluded")

    def test_conclusion_requires_non_cancelled_leaf(self):
        self._leaf("CANCELADA")
        with self.assertRaises(ValidationError):
            set_project_lifecycle(self.admin, self.project.pk, "concluded")

    def test_conclusion_rejects_pending_required_deliverable(self):
        self._leaf("COMPLETADA")
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO prueba_entregable VALUES (%s, %s, %s)", [self.project.pk, 1, "PENDIENTE"])
        with self.assertRaises(ValidationError):
            set_project_lifecycle(self.admin, self.project.pk, "concluded")

    def test_conclusion_completes_valid_project(self):
        self._leaf("COMPLETADA")
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO prueba_entregable VALUES (%s, %s, %s)", [self.project.pk, 1, "APROBADO"])
        self.assertEqual(set_project_lifecycle(self.admin, self.project.pk, "concluded"), "concluded")
        self.project.refresh_from_db()
        self.assertEqual(self.project.state_code, "COMPLETADO")

    def test_completed_target_is_idempotent(self):
        self.project.state_code = "COMPLETADO"
        self.project.save(update_fields=["state_code"])
        self.assertEqual(set_project_lifecycle(self.admin, self.project.pk, "concluded"), "concluded")

    def test_non_admin_cannot_conclude(self):
        with self.assertRaises(PermissionDenied):
            set_project_lifecycle(self.worker, self.project.pk, "concluded")
