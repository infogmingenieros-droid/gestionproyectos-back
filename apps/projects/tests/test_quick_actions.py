from uuid import uuid4

from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from ..models import Project, RelationOption, Task, TaskDependency, TaskRelation
from ..services.quick_tasks import (
    favorites,
    operate,
    set_task_favorite,
    task_revision,
    undo,
)
from ..services.task_detail import manage_relation
from ..services.tasks import manage_dependency
from .test_task_archive import QuickTaskFixture


class QuickActionsTests(QuickTaskFixture):
    def test_references_and_permission(self):
        p, a, user = self.project, self.task, self.admin
        b = Task.objects.create(project=p, name="B", state_code="PENDIENTE")
        for _ in range(2):
            set_task_favorite(user, p.pk, a.pk, True)
        self.assertEqual(len(favorites(user)), 1)
        self.assertFalse(favorites(self.worker))
        manage_dependency(user, p.pk, b.pk, a.pk, dependency_type="FS")
        with self.assertRaises(ValidationError):
            manage_dependency(user, p.pk, a.pk, b.pk, dependency_type="FS")
        for other in (b, Task.objects.create(project=p, name="C", state_code="PENDIENTE")):
            manage_relation(
                user, p.pk, a.pk, {"target_id": other.pk, "name": "  Revisión   BIM " if other == b else "REVISIÓN BIM"}
            )
        self.assertEqual(RelationOption.objects.count(), 1)
        with self.assertRaises(ValidationError):
            manage_relation(user, p.pk, a.pk, {"target_id": b.pk, "name": "revisión BIM"})
        other_project = Project.objects.create(area=p.area, name="Otro", created_by=user)
        outsider = Task.objects.create(project=other_project, name="D", state_code="PENDIENTE")
        with self.assertRaises(NotFound):
            manage_relation(user, p.pk, a.pk, {"target_id": outsider.pk, "name": "Revisión"})
        a.refresh_from_db()
        with self.assertRaises(PermissionDenied):
            operate(self.worker, p.pk, a.pk, uuid4(), "archive", task_revision(a))
        with self.assertRaisesRegex(ValidationError, "dependencias"):
            self.archive()
        self.assertEqual(TaskDependency.objects.get().dependency_type, "FS")
        manage_dependency(user, p.pk, b.pk, a.pk, remove=True)
        a.refresh_from_db()
        with self.assertRaisesRegex(ValidationError, "relaciones"):
            self.archive()
        self.assertEqual(TaskRelation.objects.filter(project=p).count(), 2)
        self.assertEqual(len(favorites(user)), 1)

    def test_unschedule_actor_and_newer_edit(self):
        self.task.start_date = timezone.localdate()
        self.task.save()
        self.task.refresh_from_db()
        args = (self.project.pk, self.task.pk, uuid4())
        receipt = operate(self.admin, *args, "unschedule", task_revision(self.task))
        with self.assertRaises(NotFound):
            undo(self.worker, *args, receipt["token"])
        Task.objects.filter(pk=self.task.pk).update(name="Editada")
        with self.assertRaisesRegex(ValidationError, "cambió"):
            undo(self.admin, *args, receipt["token"])
        self.task.refresh_from_db()
        self.assertIsNone(self.task.start_date)
