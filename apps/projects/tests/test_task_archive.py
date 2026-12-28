import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

from django.db import connection
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from apps.organization.models import Area
from apps.publications.models import ProjectPublication, PublicationAssignment
from apps.teams.models import Team, TeamMember
from apps.workers.models import Worker, WorkerArea

from ..models import (
    Project,
    ProjectFavorite,
    ProjectMember,
    ProjectTeam,
    ProyectoEstado,
    RelationOption,
    Task,
    TaskActivity,
    TaskAssignee,
    TaskDependency,
    TaskFavorite,
    TaskRelation,
)
from ..services.quick_tasks import favorites, operate, undo


class QuickTaskFixture(unittest.TestCase):
    tables = (Area, Worker, WorkerArea, Team, TeamMember, Project, ProjectFavorite, ProjectMember,
              ProjectTeam, ProyectoEstado, Task, ProjectPublication, PublicationAssignment, TaskAssignee, TaskDependency,
              TaskRelation, TaskActivity, TaskFavorite, RelationOption)

    @classmethod
    def setUpClass(cls):
        config = connection.settings_dict
        if (connection.vendor != "mysql" or config["HOST"] != "127.0.0.1"
                or config["NAME"] != "gm_test_single_area"):
            raise unittest.SkipTest("Requiere MySQL aislado")
        if connection.introspection.table_names():
            raise RuntimeError("La base aislada debe estar vacía")
        with connection.schema_editor() as editor:
            for model in cls.tables:
                editor.create_model(model)

    @classmethod
    def tearDownClass(cls):
        with connection.schema_editor() as editor:
            for model in reversed(cls.tables):
                editor.delete_model(model)

    def setUp(self):
        code = uuid4().hex[:7]
        area = Area.objects.create(name=code, code=code, active=True)
        self.admin = Worker.objects.create(rol="ADMINISTRADOR", email=code+"@example.test")
        self.worker = Worker.objects.create(rol="TRABAJADOR", email="w"+code+"@example.test")
        WorkerArea.objects.create(worker=self.worker, area=area)
        self.project = Project.objects.create(area=area, created_by=self.admin, name=code, state_code="EN_CURSO")
        ProjectMember.objects.create(project=self.project, worker=self.worker)
        self.task = Task.objects.create(project=self.project, name=code, responsible=self.worker, state_code="PENDIENTE")
        self.task.refresh_from_db()
        self.key = uuid4()

    def archive(self, actor=None, key=None):
        receipt = operate(actor or self.admin, self.project.pk, self.task.pk, key or self.key,
                          "archive", self.task.quick_revision)
        self.token = receipt["token"]
        return receipt

    def restore(self, actor=None):
        undo(actor or self.admin, self.project.pk, self.task.pk, self.key, self.token)


class TaskArchiveTests(QuickTaskFixture):
    def test_archive_restore_and_retry(self):
        TaskFavorite.objects.create(user=self.admin, task=self.task)
        self.archive()
        self.archive()
        self.assertFalse(Task.objects.filter(pk=self.task.pk).exists())
        self.assertFalse(favorites(self.admin))
        self.restore()
        self.restore()
        self.assertTrue(Task.objects.filter(pk=self.task.pk).exists())
        self.assertEqual(len(favorites(self.admin)), 1)
        self.assertEqual(TaskActivity.objects.filter(task=self.task).count(), 2)

    def test_permissions_and_deadline(self):
        ProjectMember.objects.filter(project=self.project, worker=self.worker).update(active=False)
        with self.assertRaises(NotFound):
            self.archive(self.worker)
        ProjectMember.objects.filter(project=self.project, worker=self.worker).update(active=True)
        self.archive(self.worker)
        with self.assertRaises(NotFound):
            self.restore()
        ProjectMember.objects.filter(project=self.project, worker=self.worker).update(active=False)
        with self.assertRaises(NotFound):
            self.restore(self.worker)
        ProjectMember.objects.filter(project=self.project, worker=self.worker).update(active=True)
        TaskActivity.objects.filter(task=self.task).update(created_at=timezone.now()-timedelta(seconds=11))
        with self.assertRaisesRegex(ValidationError, "venció"):
            self.restore(self.worker)
        self.assertTrue(Task.all_objects.get(pk=self.task.pk).archived)

    def test_tree_with_external_links_and_inactive_children(self):
        child = Task.objects.create(project=self.project, parent=self.task, name="Hija", state_code="PENDIENTE")
        grandchild = Task.objects.create(project=self.project, parent=child, name="Nieta", state_code="PENDIENTE")
        hidden = Task.objects.create(project=self.project, parent=child, name="Previa", archived=True, state_code="PENDIENTE")
        outside = Task.objects.create(project=self.project, name="Externa", state_code="PENDIENTE")
        TaskDependency.objects.create(project=self.project, predecessor=grandchild, successor=outside, dependency_type="SS")
        link = TaskRelation.objects.create(project=self.project, left_task=child, right_task=outside, name="QA", name_key="qa")
        self.archive(self.worker)
        self.assertEqual(list(Task.objects.filter(project=self.project)), [outside])
        self.assertFalse(TaskRelation.objects.filter(pk=link.pk).exists())
        self.assertFalse(TaskDependency.objects.filter(project=self.project).exists())
        self.restore(self.worker)
        self.assertEqual(Task.objects.filter(project=self.project).count(), 4)
        self.assertFalse(Task.objects.filter(pk=hidden.pk).exists())
        self.assertEqual(TaskRelation.objects.get(pk=link.pk).name, "QA")
        self.assertEqual(TaskDependency.objects.get(project=self.project).dependency_type, "SS")
        self.key = uuid4()
        self.task.refresh_from_db()
        self.archive(self.worker)
        Task.objects.filter(pk=outside.pk).update(name="Cambio externo")
        with self.assertRaises(ValidationError):
            self.restore(self.worker)
        self.assertEqual(Task.objects.filter(project=self.project).count(), 1)
        self.assertFalse(TaskRelation.objects.filter(pk=link.pk).exists())

    def test_rejects_changes(self):
        Task.objects.filter(pk=self.task.pk).update(name="Otra")
        with self.assertRaisesRegex(ValidationError, "cambió"):
            self.archive()

    def test_subtask_and_concurrent_edit_before_undo(self):
        parent = self.task
        self.task = Task.objects.create(project=self.project, parent=parent, name="Hija", state_code="PENDIENTE")
        self.task.refresh_from_db()
        self.archive()
        self.restore()
        self.task.refresh_from_db()
        self.assertEqual(self.task.parent_id, parent.pk)
        self.key = uuid4()
        self.archive()
        Task.all_objects.filter(pk=self.task.pk).update(name="Cambio concurrente")
        with self.assertRaisesRegex(ValidationError, "cambió"):
            self.restore()
        self.assertTrue(Task.all_objects.get(pk=self.task.pk).archived)

    def test_unschedule_retry_token_and_undo(self):
        start = timezone.localdate()
        due = start + timedelta(days=3)
        self.task.start_date, self.task.due_date = start, due
        self.task.save()
        self.task.refresh_from_db()
        args = (self.admin, self.project.pk, self.task.pk, self.key, "unschedule", self.task.quick_revision)
        receipt = operate(*args)
        self.assertEqual(operate(*args)["expires"], receipt["expires"])
        self.task.refresh_from_db()
        self.assertIsNone(self.task.start_date)
        self.assertIsNone(self.task.due_date)
        with self.assertRaises(ValidationError):
            undo(*args[:4], receipt["token"] + "x")
        with self.assertRaises(NotFound):
            undo(*args[:3], uuid4(), receipt["token"])
        undo(*args[:4], receipt["token"])
        undo(*args[:4], receipt["token"])
        self.assertTrue(operate(*args)["undone"])
        self.task.refresh_from_db()
        self.assertEqual((self.task.start_date, self.task.due_date), (start, due))
        self.assertEqual(TaskActivity.objects.filter(task=self.task).count(), 2)

    def test_simultaneous_archive(self):
        barrier = Barrier(2)

        def attempt(key):
            try:
                barrier.wait(timeout=5)
                self.archive(key=key)
                return True
            except NotFound:
                return False
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(attempt, [uuid4(), uuid4()])), 1)
        self.assertEqual(TaskActivity.objects.filter(task=self.task, action="archive").count(), 1)
