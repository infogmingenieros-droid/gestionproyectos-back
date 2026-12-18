import json
import os
import unittest
from datetime import timedelta

from django.db import connection
from django.test import Client, TestCase
from django.utils import timezone

from apps.authentication.models import AuthToken
from apps.authentication.tokens import issue_access
from apps.organization.models import Area, Specialty
from apps.projects.models import (
    Project,
    ProjectFavorite,
    ProjectMember,
    ProjectRequirement,
    ProjectState,
    ProjectTaskStatus,
    ProjectTeam,
    ProjectType,
    RelationOption,
    Task,
    TaskActivity,
    TaskAssignee,
    TaskDependency,
    TaskLabel,
    TaskOrder,
    TaskRelation,
    TaskState,
    TaskStateDefinition,
    TaskStatusTemplate,
    TaskTransition,
)
from apps.teams.models import Team, TeamMember
from apps.workers.models import Worker, WorkerArea


class ProjectContractTests(TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("AUTH_TEST_SQLITE") != "1" or connection.vendor != "sqlite":
            raise unittest.SkipTest("Contract tests require the isolated SQLite mode")
        cls.tables = [
            Area,
            Specialty,
            Worker,
            WorkerArea,
            Team,
            TeamMember,
            AuthToken,
            ProjectType,
            ProjectState,
            TaskState,
            TaskTransition,
            Project,
            ProjectFavorite,
            ProjectMember,
            ProjectRequirement,
            ProjectTaskStatus,
            TaskStateDefinition,
            TaskStatusTemplate,
            Task,
            TaskAssignee,
            TaskDependency,
            TaskLabel,
            TaskRelation,
            RelationOption,
            TaskActivity,
            ProjectTeam,
            TaskOrder,
        ]
        existing = set(connection.introspection.table_names())
        with connection.schema_editor() as editor:
            for model in cls.tables:
                if model._meta.db_table not in existing:
                    editor.create_model(model)
        super().setUpClass()

    def setUp(self):
        self.area = Area.objects.create(code="CT_A", name="Área contrato", active=True)
        ProjectType.objects.create(code="GENERAL", name="General")
        ProjectState.objects.create(code="PLANIFICADO", name="Planificado")
        self.admin = self.account("admin_ct", "ADMINISTRADOR")
        self.worker = self.account("worker_ct", "TRABAJADOR", self.area)
        self.client = Client()

    def account(self, code, role, area=None):
        return Worker.objects.create(
            code=code,
            area=area,
            first_names="Nombre",
            last_names=code,
            email=f"{code}@example.invalid",
            password="!",
            rol=role,
            active=True,
        )

    def auth(self, user):
        token = issue_access(user, timezone.now() + timedelta(hours=1))
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def payload(self, **changes):
        data = {
            "name": "Proyecto contrato",
            "description": "Descripción inicial",
            "area_ids": [self.area.pk],
            "mode": "available",
            "worker_ids": [],
            "worker_contribute": False,
        }
        data.update(changes)
        return data

    def create(self, **changes):
        return self.client.post(
            "/api/projects/",
            data=json.dumps(self.payload(**changes)),
            content_type="application/json",
            **self.auth(self.admin),
        )

    def patch(self, project_id, data, user=None):
        return self.client.patch(
            f"/api/projects/{project_id}/",
            data=json.dumps(data),
            content_type="application/json",
            **self.auth(user or self.admin),
        )

    def test_create_returns_201_and_creator_becomes_first_responsable(self):
        response = self.create()
        self.assertEqual(response.status_code, 201)
        project = Project.objects.get(pk=response.json()["id"])
        members = ProjectMember.objects.filter(project=project)
        self.assertEqual(members.count(), 1)
        self.assertEqual(members.get(worker=self.admin).project_role, "RESPONSABLE")
        self.assertTrue(project.available)
        self.assertEqual(project.start_date, timezone.localdate())
        detail = self.client.get(f"/api/projects/{project.pk}/", **self.auth(self.admin))
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["id"], project.pk)

    def test_create_maps_default_permission_to_worker_flags(self):
        project = Project.objects.get(pk=self.create(worker_contribute=True).json()["id"])
        self.assertTrue(project.worker_edit)
        self.assertTrue(project.worker_create)
        self.assertTrue(project.worker_state)

        readonly = Project.objects.get(pk=self.create().json()["id"])
        self.assertFalse(readonly.worker_edit)
        self.assertFalse(readonly.worker_create)
        self.assertFalse(readonly.worker_state)

    def test_create_requires_admin_and_valid_payload(self):
        response = self.client.post(
            "/api/projects/",
            data=json.dumps(self.payload()),
            content_type="application/json",
            **self.auth(self.worker),
        )
        self.assertEqual(response.status_code, 403)

        self.assertEqual(self.create(name="").status_code, 400)
        self.assertEqual(self.create(area_ids=[]).status_code, 400)
        self.assertEqual(self.create(extra_field="x").status_code, 400)
        self.assertEqual(Project.objects.count(), 0)

    def test_patch_updates_the_fields_project_form_edits(self):
        project_id = self.create().json()["id"]
        response = self.patch(
            project_id,
            {
                "name": "Proyecto renombrado",
                "description": "Descripción editable",
                "area_ids": [self.area.pk],
                "worker_contribute": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        project = Project.objects.get(pk=project_id)
        self.assertEqual(project.name, "Proyecto renombrado")
        self.assertEqual(project.description, "Descripción editable")
        self.assertTrue(project.worker_edit)

    def test_patch_moves_start_date_within_project_range(self):
        project_id = self.create().json()["id"]
        today = timezone.localdate()
        response = self.patch(project_id, {"start_date": today.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Project.objects.get(pk=project_id).start_date, today)

        late = (today + timedelta(days=3)).isoformat()
        self.assertEqual(
            self.patch(project_id, {"start_date": late, "end_date": today.isoformat()}).status_code,
            400,
        )
        self.assertEqual(
            self.patch(project_id, {"end_date": (today - timedelta(days=1)).isoformat()}).status_code,
            400,
        )

    def test_patch_requires_admin_and_rejects_unknown_fields(self):
        project_id = self.create().json()["id"]
        self.assertEqual(
            self.patch(project_id, {"name": "Otro"}, user=self.worker).status_code,
            403,
        )
        self.assertEqual(self.patch(project_id, {"start_date_typo": "2026-01-01"}).status_code, 400)

    def delete(self, project_id, user=None):
        return self.client.delete(f"/api/projects/{project_id}/", **self.auth(user or self.admin))

    def test_delete_archives_the_project_and_hides_it_from_detail_and_list(self):
        project_id = self.create().json()["id"]

        self.assertEqual(self.delete(project_id, user=self.worker).status_code, 403)
        self.assertFalse(Project.objects.get(pk=project_id).archived)

        self.assertEqual(self.delete(project_id).status_code, 204)
        self.assertTrue(Project.objects.get(pk=project_id).archived)
        self.assertEqual(
            self.client.get(f"/api/projects/{project_id}/", **self.auth(self.admin)).status_code,
            404,
        )
        self.assertEqual(self.delete(project_id).status_code, 404)
        listed = self.client.get("/api/projects/", **self.auth(self.admin)).json()
        self.assertNotIn(project_id, [row["id"] for row in listed["results"]])
