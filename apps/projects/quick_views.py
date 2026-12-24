from rest_framework import serializers
from rest_framework.response import Response

from .models import RelationOption
from .services import quick_tasks
from .services.access import project_for_user, require_admin, task_for_user
from .views import ProjectApiView


class OperationInput(serializers.Serializer):
    action = serializers.ChoiceField(choices=("unschedule", "archive"))
    key = serializers.UUIDField()
    revision = serializers.CharField(max_length=100)


class FavoritesView(ProjectApiView):
    def get(self, request):
        return Response(quick_tasks.favorites(request.user))


class TaskFavoriteView(ProjectApiView):
    def put(self, request, project_id, task_id):
        quick_tasks.set_task_favorite(request.user, project_id, task_id, True)
        return Response(status=204)

    def delete(self, request, project_id, task_id):
        quick_tasks.set_task_favorite(request.user, project_id, task_id, False)
        return Response(status=204)


class RelationOptionsView(ProjectApiView):
    def get(self, request, project_id, task_id):
        require_admin(request.user)
        project = project_for_user(request.user, project_id)
        task_for_user(request.user, project, task_id)
        return Response(
            list(RelationOption.objects.filter(project=project).order_by("id").values_list("name", flat=True))
        )


class TaskOperationView(ProjectApiView):
    def post(self, request, project_id, task_id):
        payload = OperationInput(data=request.data)
        payload.is_valid(raise_exception=True)
        return Response(quick_tasks.operate(request.user, project_id, task_id, **payload.validated_data))


class UndoInput(serializers.Serializer):
    token = serializers.CharField(max_length=512)


class TaskUndoView(ProjectApiView):
    def post(self, request, project_id, task_id, key):
        payload = UndoInput(data=request.data)
        payload.is_valid(raise_exception=True)
        quick_tasks.undo(request.user, project_id, task_id, key, payload.validated_data["token"])
        return Response(status=204)
