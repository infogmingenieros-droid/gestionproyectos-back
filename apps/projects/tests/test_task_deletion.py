from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
import uuid

from django.db import connection
from django.test import SimpleTestCase
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.organization.models import Area, Specialty
from apps.projects.models import (
    Project,
    ProjectMember,
    ProyectoEstado,
    QuickTaskOperation,
    Task,
    TaskActivity,
    TaskAssignee,
    TaskCalendarIntent,
    TaskDependency,
    TaskFavorite,
    TaskLabel,
    TaskOrder,
    TaskRelation,
)
from apps.projects.services.presentation import task_snapshots
from apps.projects.services.tasks import delete_task
from apps.workers.models import Worker


class TaskDeletionTests(SimpleTestCase):
    databases = {"default"}

    @classmethod
    def setUpClass(cls):
        cls.unmanaged_models = (Area, Specialty, Worker, Project, ProjectMember, ProyectoEstado, Task, TaskDependency)
        with connection.schema_editor() as editor:
            for model in cls.unmanaged_models:
                editor.create_model(model)

    @classmethod
    def tearDownClass(cls):
        with connection.schema_editor() as editor:
            for model in reversed(cls.unmanaged_models):
                editor.delete_model(model)

    def setUp(self):
        self.today = timezone.localdate()
        self.area = Area.objects.create(code="QA", name="Área QA", active=True)
        self.admin = self.worker("admin", "ADMINISTRADOR")
        self.member = self.worker("member")
        self.outsider = self.worker("outsider")

    def tearDown(self):
        tables = (
            TaskRelation,
            TaskDependency,
            TaskOrder,
            TaskCalendarIntent,
            TaskFavorite,
            QuickTaskOperation,
            TaskActivity,
            TaskLabel,
            TaskAssignee,
            Task,
            ProjectMember,
            ProyectoEstado,
            Project,
            Worker,
            Specialty,
            Area,
        )
        with connection.cursor() as cursor:
            for model in tables:
                cursor.execute(f'DELETE FROM "{model._meta.db_table}"')

    def worker(self, code, role="TRABAJADOR"):
        return Worker.objects.create(
            code=code,
            area=self.area,
            first_names="Prueba",
            last_names=code,
            email=f"{code}@example.invalid",
            password="!",
            rol=role,
            active=True,
        )

    def project(self, state_code="PENDIENTE"):
        return Project.objects.create(
            name="Proyecto QA",
            area=self.area,
            state_code=state_code,
            available=True,
            start_date=self.today,
            end_date=self.today + timedelta(days=30),
            created_by=self.admin,
        )

    def task(self, project, name, *, parent=None, responsible=None):
        return Task.objects.create(
            project=project,
            parent=parent,
            name=name,
            responsible=responsible,
            state_code="PENDIENTE",
            start_date=self.today,
            due_date=self.today + timedelta(days=1),
            priority=3,
        )

    def test_active_member_can_delete_tree_and_all_related_rows(self):
        project = self.project()
        ProjectMember.objects.create(project=project, worker=self.member, active=True)
        outside = self.task(project, "Externa", responsible=self.admin)
        root = self.task(project, "Raíz", responsible=self.admin)
        child = self.task(project, "Hija", parent=root, responsible=self.member)
        grandchild = self.task(project, "Nieta", parent=child)
        outside_label = TaskLabel.objects.create(task=outside, name="Conservar", kind="technical")
        outside_activity = TaskActivity.objects.create(
            project=project,
            task=outside,
            operation_id=str(uuid.uuid4()),
            actor_id=self.admin.pk,
            actor_name="Admin",
            action="renamed",
        )
        TaskLabel.objects.create(task=child, name="Temporal", kind="technical")
        TaskAssignee.objects.create(task=child, worker=self.member)
        TaskFavorite.objects.create(user=self.member, task=grandchild)
        TaskCalendarIntent.objects.create(
            actor=self.member,
            task=root,
            key=uuid.uuid4(),
            payload_hash="hash",
            expected_revision=0,
            expires_at=timezone.now() + timedelta(hours=1),
        )
        QuickTaskOperation.objects.create(
            id=uuid.uuid4(),
            task=grandchild,
            user=self.member,
            action="unschedule",
            before={},
            revision="rev",
            expires=timezone.now() + timedelta(hours=1),
        )
        TaskOrder.objects.create(task=root, position=Decimal("1024"))
        TaskActivity.objects.create(
            project=project,
            task=child,
            operation_id=str(uuid.uuid4()),
            actor_id=self.member.pk,
            actor_name="Member",
            action="renamed",
        )
        TaskRelation.objects.create(project=project, left_task=root, right_task=child, name="bloquea", name_key="bloquea")
        TaskRelation.objects.create(project=project, left_task=outside, right_task=root, name="bloquea", name_key="bloquea")
        TaskDependency.objects.create(project=project, predecessor=child, successor=outside, dependency_type="FS")
        TaskDependency.objects.create(project=project, predecessor=outside, successor=root, dependency_type="SS")

        with patch("apps.projects.services.tasks.project_for_user", return_value=project):
            delete_task(self.member, project.pk, root.pk)

        self.assertFalse(Task.objects.filter(pk__in=[root.pk, child.pk, grandchild.pk]).exists())
        self.assertTrue(Task.objects.filter(pk=outside.pk).exists())
        self.assertTrue(TaskLabel.objects.filter(pk=outside_label.pk).exists())
        self.assertTrue(TaskActivity.objects.filter(pk=outside_activity.pk).exists())
        self.assertFalse(TaskLabel.objects.filter(task_id__in=[root.pk, child.pk, grandchild.pk]).exists())
        self.assertFalse(TaskAssignee.objects.filter(task_id__in=[root.pk, child.pk, grandchild.pk]).exists())
        self.assertFalse(TaskFavorite.objects.filter(task_id__in=[root.pk, child.pk, grandchild.pk]).exists())
        self.assertFalse(TaskCalendarIntent.objects.filter(task_id__in=[root.pk, child.pk, grandchild.pk]).exists())
        self.assertFalse(QuickTaskOperation.objects.filter(task_id__in=[root.pk, child.pk, grandchild.pk]).exists())
        self.assertFalse(TaskOrder.objects.filter(task_id__in=[root.pk, child.pk, grandchild.pk]).exists())
        self.assertFalse(TaskActivity.objects.filter(task_id__in=[root.pk, child.pk, grandchild.pk]).exists())
        self.assertFalse(TaskRelation.objects.filter(project=project).exists())
        self.assertFalse(TaskDependency.objects.filter(project=project).exists())

    def test_assignment_and_edit_rights_do_not_authorize_non_members(self):
        project = self.project()
        project.worker_edit = True
        project.worker_state = True
        project.save(update_fields=["worker_edit", "worker_state"])
        task = self.task(project, "Asignada", responsible=self.outsider)
        TaskAssignee.objects.create(task=task, worker=self.outsider)
        with patch("apps.projects.services.tasks.project_for_user", return_value=project):
            with self.assertRaisesMessage(
                PermissionDenied,
                "Solo el Administrador o los integrantes activos del proyecto pueden eliminar tareas",
            ):
                delete_task(self.outsider, project.pk, task.pk)
            ProjectMember.objects.create(project=project, worker=self.outsider, active=False)
            with self.assertRaises(PermissionDenied):
                delete_task(self.outsider, project.pk, task.pk)
        self.assertTrue(Task.objects.filter(pk=task.pk).exists())

    def test_snapshot_and_service_enforce_membership_and_closed_project(self):
        project = self.project()
        ProjectMember.objects.create(project=project, worker=self.member, active=True)
        task = self.task(project, "Visible", responsible=self.member)

        self.assertTrue(task_snapshots([task], project, self.admin)[0]["permissions"]["delete"])
        self.assertTrue(task_snapshots([task], project, self.member)[0]["permissions"]["delete"])
        self.assertFalse(task_snapshots([task], project, self.outsider)[0]["permissions"]["delete"])

        with patch("apps.projects.services.tasks.project_for_user", return_value=project):
            delete_task(self.admin, project.pk, task.pk)
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())

        closed = self.project("COMPLETADO")
        closed_task = self.task(closed, "Cerrada")
        self.assertFalse(task_snapshots([closed_task], closed, self.admin)[0]["permissions"]["delete"])
        with patch("apps.projects.services.tasks.project_for_user", return_value=closed):
            with self.assertRaisesMessage(ValidationError, "El proyecto está cerrado"):
                delete_task(self.admin, closed.pk, closed_task.pk)
        self.assertTrue(Task.objects.filter(pk=closed_task.pk).exists())
