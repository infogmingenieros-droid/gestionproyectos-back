import unittest
from datetime import timedelta

from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.organization.models import Area
from apps.publications.models import (
    ProjectPublication,
    PublicationAssignment,
    PublicationState,
)
from apps.teams.models import Team, TeamMember
from apps.workers.models import Worker, WorkerArea

from ..models import Project, ProjectFavorite, ProjectMember, ProjectTeam, ProyectoEstado, Task
from ..services.access import project_for_user
from ..services.dashboard import portfolio
from ..services.lifecycle import (
    area_projects,
    change_project_state,
    reopen_project,
    start_project,
)
from ..services.listings import project_queryset
from ..services.projects import project_snapshots


class ProjectStateTests(unittest.TestCase):
    tables = (Area, Worker, WorkerArea, Team, TeamMember, Project, ProjectFavorite, ProjectMember,
              ProjectTeam, ProyectoEstado, Task, ProjectPublication, PublicationAssignment)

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
        self.atomic = transaction.atomic()
        self.atomic.__enter__()
        self.addCleanup(self.atomic.__exit__, None, None, None)
        self.addCleanup(transaction.set_rollback, True)
        self.area = Area.objects.create(name="Pruebas", code="QA", active=True)
        self.admin = Worker.objects.create(code="A", rol="ADMINISTRADOR", area=self.area)
        self.worker = Worker.objects.create(code="B", rol="TRABAJADOR", area=self.area)
        self.project = Project.objects.create(area=self.area, created_by=self.admin, name="Proyecto")
        ProjectMember.objects.create(project=self.project, worker=self.admin, project_role="RESPONSABLE")
        ProjectMember.objects.create(project=self.project, worker=self.worker)
        today = timezone.localdate()
        self.notice = ProjectPublication.objects.create(
            project=self.project, state=PublicationState.OPEN, title="Convocatoria", description="QA",
            opening_date=today, closing_date=today, vacancies=1, weekly_hours=10,
        )

    def listing(self, user):
        return project_snapshots(project_queryset(user, {"search": ""}), user)

    def test_reopening_requires_admin_matching_area_and_dedicated_action(self):
        with self.assertRaises(ValidationError):
            reopen_project(self.admin, self.project.pk, self.area.pk)
        self.project.state_code = "COMPLETADO"
        self.project.save(update_fields=["state_code"])
        with self.assertRaises(PermissionDenied):
            reopen_project(self.worker, self.project.pk, self.area.pk)
        with self.assertRaises(ValidationError):
            reopen_project(self.admin, self.project.pk, self.area.pk + 1)
        with self.assertRaises(ValidationError):
            change_project_state(self.admin, self.project.pk, "EN_CURSO")
        self.project.refresh_from_db()
        self.assertEqual(self.project.state_code, "COMPLETADO")

    def test_reopening_checks_reservations_and_responsible_without_changing_tasks(self):
        self.project.state_code = "COMPLETADO"
        self.project.save(update_fields=["state_code"])
        task = Task.objects.create(project=self.project, name="Final", state_code="COMPLETADA")
        today = timezone.localdate()
        reservation = PublicationAssignment.objects.create(
            project=self.project, publication=self.notice, worker=self.worker,
            start_date=today, end_date=today, weekly_hours=10,
        )
        with self.assertRaisesRegex(ValidationError, "reservas"):
            reopen_project(self.admin, self.project.pk, self.area.pk)
        reservation.cancelled = True
        reservation.save(update_fields=["cancelled"])
        responsible = ProjectMember.objects.filter(project=self.project, worker=self.admin)
        responsible.update(active=False)
        with self.assertRaisesRegex(ValidationError, "responsable"):
            reopen_project(self.admin, self.project.pk, self.area.pk)
        responsible.update(active=True)
        reopen_project(self.admin, self.project.pk, self.area.pk)
        self.project.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(self.project.state_code, "EN_CURSO")
        self.assertEqual(task.state_code, "COMPLETADA")

    def test_publication_only_until_start(self):
        self.assertEqual(self.listing(self.admin), [])
        self.assertEqual(self.listing(self.worker), [])
        with self.assertRaises(NotFound):
            project_for_user(self.worker, self.project.pk)
        with self.assertRaises(PermissionDenied):
            change_project_state(self.worker, self.project.pk, "EN_CURSO")
        change_project_state(self.admin, self.project.pk, "EN_CURSO")
        self.assertEqual(self.listing(self.worker)[0]["state_code"], "EN_CURSO")
        self.notice.refresh_from_db()
        self.assertEqual(self.notice.state, PublicationState.OPEN)

    def test_only_current_vacancies_hide_unstarted_projects(self):
        for state in (PublicationState.DRAFT, PublicationState.CLOSED, PublicationState.CANCELLED):
            self.notice.state = state
            self.notice.save()
            self.assertEqual(self.listing(self.admin)[0]["state_code"], "PENDIENTE")
        self.notice.state = PublicationState.OPEN
        self.notice.closing_date -= timedelta(days=1)
        self.notice.save()
        self.assertEqual(self.listing(self.admin)[0]["state_code"], "PENDIENTE")
        self.notice.closing_date = timezone.localdate()
        self.notice.save()
        PublicationAssignment.objects.create(
            project=self.project, publication=self.notice, worker=self.worker,
            start_date=timezone.localdate(), end_date=timezone.localdate(), weekly_hours=10,
        )
        self.assertEqual(self.listing(self.admin)[0]["state_code"], "PENDIENTE")

    def test_existing_work_takes_priority_in_lists_and_dashboard(self):
        Task.objects.create(project=self.project, name="Primera", state_code="PENDIENTE")
        self.assertEqual(self.listing(self.worker)[0]["state_code"], "EN_CURSO")
        with self.assertRaises(ValidationError):
            change_project_state(self.admin, self.project.pk, "PENDIENTE")
        rows, _, _ = portfolio(area_projects(Project.objects.all()), Task.objects.all())
        self.assertEqual(rows[0]["state_code"], "EN_CURSO")
        self.project.refresh_from_db()
        self.assertEqual(self.project.state_code, "PENDIENTE")
        self.project.state_code = "COMPLETADO"
        self.project.save()
        self.assertEqual(self.listing(self.admin)[0]["state_code"], "COMPLETADO")

    def test_start_is_idempotent_and_list_query_count_is_constant(self):
        start_project(self.project)
        with CaptureQueriesContext(connection) as queries:
            start_project(self.project)
        self.assertEqual(len(queries), 0)
        Project.objects.bulk_create([
            Project(area=self.area, created_by=self.admin, name=f"Prueba {i}") for i in range(12)
        ])
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(len(self.listing(self.admin)), 13)
        self.assertEqual(len(queries), 1)
