from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.authentication.security import IsAdministrator
from apps.organization.services.areas import active_area_options
from apps.organization.models import Specialty

from .serializers import (
    DependencySerializer,
    MyWorkPrioritiesQuerySerializer,
    MyWorkPrioritiesResponseSerializer,
    MyWorkRecentQuerySerializer,
    MyWorkRecentResponseSerializer,
    MyWorkSummaryResponseSerializer,
    MyWorkTasksQuerySerializer,
    MyWorkTasksResponseSerializer,
    MyWorkUpcomingQuerySerializer,
    MyWorkUpcomingResponseSerializer,
    ProjectCreateSerializer,
    ProjectContributionSerializer,
    ProjectUpdateSerializer,
    ProjectListQuerySerializer,
    ProjectLifecycleSerializer,
    ProjectReopenSerializer,
    ProjectFavoriteSerializer,
    ProjectMetricsQuerySerializer,
    ProjectMetricsResponseSerializer,
    ProjectMemberRoleSerializer,
    ProjectTaskConfigurationSerializer,
    TaskCreateSerializer,
    TaskEditSerializer,
    TaskStateSerializer,
    TaskStatusTemplateSerializer,
    TaskRelationSerializer,
    TaskMoveSerializer,
    TaskTitleSerializer,
    TaskDescriptionSerializer,
    TaskAssigneesSerializer,
    TaskDatesSerializer,
    ProyectoEstadoBulkSerializer,
    ProyectoEstadoCreateSerializer,
    ProyectoEstadoDeleteSerializer,
    ProyectoEstadoPatchSerializer,
    ProyectoEstadoSerializer,
)
from .services.access import project_for_user, require_admin, task_for_user, tasks_for_user
from .services.charts import project_chart_data
from .services.dependency_undo import issue_undo
from .services.favorites import set_project_favorite
from .services.listings import project_area_page, project_page
from .services.lifecycle import reopen_project, set_project_lifecycle
from .services.my_work import my_work_page, my_work_priorities, my_work_recent, my_work_summary, my_work_upcoming
from .services.presentation import task_snapshot, task_snapshots
from .services.projects import add_project_participants, archive_project, create_project, project_snapshot, set_project_contribution, set_project_member_role, update_project, worker_candidates
from .services.tasks import change_task_state, create_task, delete_task, edit_task, manage_dependency
from .services.project_statuses import (
    create_project_estado,
    delete_project_estado,
    list_project_estados,
    replace_project_estados,
    update_project_estado,
)
from .services.statuses import catalog_states, configure_task_states, status_configuration
from .services.state_templates import project_templates, save_template
from .services.activity import activity_page, cursor_value
from .services.task_detail import detail_context, subtask_page, relation_candidates, relation_page, manage_relation
from .services.teams import team_options, project_team_options
from .services.state_templates import preset_templates
from .services.ordering import move_task
from .dashboard_serializers import (
    DashboardQuerySerializer, DashboardStatisticsSerializer, DashboardTaskPageSerializer, DashboardTaskQuerySerializer,
)
from .services.dashboard import dashboard_statistics, dashboard_tasks


class ProjectApiView(APIView):
    pass


class ProjectCatalogView(ProjectApiView):
    def get(self, request):

        return Response(
            {
                "creation_date": timezone.localdate(),
                "specialties": list(Specialty.objects.values("id", "name")),
                "task_templates": preset_templates(),
                "areas": active_area_options() if request.user.global_role == "ADMINISTRADOR" else [],
                "states": catalog_states(),
                "priorities": [
                    {"code": code, "name": name}
                    for code, name in ((1, "Urgente"), (2, "Alta"), (3, "Normal"), (4, "Baja"))
                ],
            }
        )


class ProjectWorkersView(ProjectApiView):
    permission_classes = [IsAdministrator]

    def get(self, request):
        try:
            ids = [int(value) for value in request.query_params.get("area_ids", "").split(",") if value]
        except ValueError:
            raise ValidationError({"area_ids": "Selecciona áreas válidas"}) from None
        search = request.query_params.get("q", "").strip()
        if len(search) > 100 or len(ids) > 100 or len(set(ids)) != len(ids) or any(value < 1 for value in ids):
            raise ValidationError({"detail": "Filtros no válidos"})
        return Response(worker_candidates(ids, search))


class ProjectAreasView(ProjectApiView):
    def get(self, request):
        serializer = ProjectListQuerySerializer(data=request.query_params.dict())
        serializer.is_valid(raise_exception=True)
        return Response(project_area_page(request.user, serializer.validated_data))


class ProjectListView(ProjectApiView):
    serializer_class = ProjectCreateSerializer

    def get(self, request):
        serializer = ProjectListQuerySerializer(data=request.query_params.dict())
        serializer.is_valid(raise_exception=True)
        return Response(project_page(request.user, serializer.validated_data))

    def post(self, request):
        require_admin(request.user)
        serializer = ProjectCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        project = create_project(request.user, serializer.validated_data)
        return Response(project_snapshot(project, request.user, detailed=True), status=201)


class ProjectDetailView(ProjectApiView):
    serializer_class = ProjectUpdateSerializer

    def get(self, request, project_id):
        return Response(project_snapshot(project_for_user(request.user, project_id), request.user, detailed=True))

    def patch(self, request, project_id):
        serializer = ProjectUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(update_project(request.user, project_id, serializer.validated_data))

    def delete(self, request, project_id):
        archive_project(request.user, project_id)
        return Response(status=204)


class ProjectLifecycleView(ProjectApiView):
    permission_classes = [IsAdministrator]
    serializer_class = ProjectLifecycleSerializer

    def patch(self, request, project_id):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        state = set_project_lifecycle(request.user, project_id, serializer.validated_data["lifecycle_state"])
        return Response({"lifecycle_state": state})


class ProjectReopenView(ProjectApiView):
    permission_classes = (IsAdministrator,)
    serializer_class = ProjectReopenSerializer

    def post(self, request, project_id):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        project = reopen_project(request.user, project_id, serializer.validated_data["area_id"])
        return Response(project_snapshot(project, request.user, detailed=True))


class ProjectMemberRoleView(ProjectApiView):
    serializer_class = ProjectMemberRoleSerializer

    def put(self, request, project_id, worker_id):
        serializer = ProjectMemberRoleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        participants = set_project_member_role(
            request.user, project_id, worker_id, serializer.validated_data["role"]
        )
        return Response(participants)


class ProjectContributionView(ProjectApiView):
    serializer_class = ProjectContributionSerializer

    def put(self, request, project_id):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        project = set_project_contribution(request.user, project_id, serializer.validated_data["worker_contribute"])
        return Response(project_snapshot(project, request.user, detailed=True))


class ProjectMembersView(ProjectApiView):
    def post(self, request, project_id):
        return Response(add_project_participants(request.user, project_id, request.data))



class DashboardTasksView(ProjectApiView):
    @extend_schema(parameters=[DashboardTaskQuerySerializer], responses=DashboardTaskPageSerializer)
    def get(self, request):
        query = DashboardTaskQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(DashboardTaskPageSerializer(dashboard_tasks(request.user, query.validated_data)).data)


class DashboardStatisticsView(ProjectApiView):
    @extend_schema(parameters=[DashboardQuerySerializer], responses=DashboardStatisticsSerializer,
                   description="Indicadores actuales del alcance autorizado. El periodo filtra las altas, los cierres estimados y el cumplimiento.")
    def get(self, request):
        query = DashboardQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(DashboardStatisticsSerializer(dashboard_statistics(request.user, query.validated_data)).data)


class ProjectChartsView(ProjectApiView):
    serializer_class = ProjectMetricsResponseSerializer

    @extend_schema(
        parameters=[ProjectMetricsQuerySerializer],
        responses={200: ProjectMetricsResponseSerializer},
    )
    def get(self, request, project_id):
        params = request.query_params.dict() if hasattr(request.query_params, "dict") else dict(request.query_params)
        serializer = ProjectMetricsQuerySerializer(data=params)
        serializer.is_valid(raise_exception=True)
        view_mode = serializer.validated_data.get("view", "all")
        data = project_chart_data(request.user, project_id, view=view_mode)
        return Response(ProjectMetricsResponseSerializer(data).data)


class ProjectTeamsView(ProjectApiView):
    permission_classes = [IsAdministrator]

    def get(self, request):
        try:
            area = int(request.query_params.get("area_id", "0"))
        except ValueError:
            raise ValidationError({"area_id": "Selecciona un área válida"}) from None
        if area < 1:
            raise ValidationError({"area_id": "Selecciona un área válida"})
        return Response(team_options(area))


class TaskTeamsView(ProjectApiView):
    def get(self, request, project_id):
        return Response(project_team_options(request.user, project_id))


class TaskMoveView(ProjectApiView):
    def post(self, request, project_id, task_id):
        serializer = TaskMoveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(move_task(request.user, project_id, task_id, serializer.validated_data))


class ProjectFavoriteView(ProjectApiView):
    def put(self, request, project_id):
        return Response(ProjectFavoriteSerializer(set_project_favorite(request.user, project_id, True)).data)

    def delete(self, request, project_id):
        return Response(ProjectFavoriteSerializer(set_project_favorite(request.user, project_id, False)).data)


class TaskListView(ProjectApiView):
    serializer_class = TaskCreateSerializer

    def get(self, request, project_id):
        project = project_for_user(request.user, project_id)
        return Response(
            task_snapshots(
                tasks_for_user(request.user, project).select_related("responsible", "estado").order_by("id"),
                project,
                request.user,
            )
        )

    def post(self, request, project_id):
        serializer = TaskCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = create_task(request.user, project_id, serializer.validated_data)
        return Response(task_snapshot(task, task.project, request.user), status=201)


class ProjectTaskStatesView(ProjectApiView):
    serializer_class = ProjectTaskConfigurationSerializer

    def get(self, request, project_id):
        project = project_for_user(request.user, project_id)
        return Response(status_configuration(project, request.user))

    def patch(self, request, project_id):
        require_admin(request.user)
        serializer = ProjectTaskConfigurationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(configure_task_states(request.user, project_id, serializer.validated_data))


class ProjectEstadosView(ProjectApiView):
    def get(self, request, project_id):
        estados = list_project_estados(request.user, project_id, include_usage=True)
        return Response(ProyectoEstadoSerializer(estados, many=True).data)

    def post(self, request, project_id):
        serializer = ProyectoEstadoCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        estado = create_project_estado(request.user, project_id, serializer.validated_data)
        return Response(ProyectoEstadoSerializer(estado).data, status=201)

    def put(self, request, project_id):
        serializer = ProyectoEstadoBulkSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        estados = replace_project_estados(request.user, project_id, serializer.validated_data)
        return Response(ProyectoEstadoSerializer(estados, many=True).data)


class ProjectEstadoDetailView(ProjectApiView):
    def patch(self, request, estado_id):
        serializer = ProyectoEstadoPatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        estado = update_project_estado(request.user, estado_id, serializer.validated_data)
        return Response(ProyectoEstadoSerializer(estado).data)

    def delete(self, request, estado_id):
        serializer = ProyectoEstadoDeleteSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        delete_project_estado(
            request.user,
            estado_id,
            replacement_estado_id=serializer.validated_data.get("replacement_estado_id"),
        )
        return Response(status=204)


class TaskStatusTemplatesView(ProjectApiView):
    permission_classes = [IsAdministrator]

    def get(self, request, project_id):
        return Response(project_templates(request.user, project_id))

    def post(self, request, project_id):
        serializer = TaskStatusTemplateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(save_template(request.user, project_id, serializer.validated_data), status=201)


class TaskStatusTemplateView(ProjectApiView):
    permission_classes = [IsAdministrator]

    def put(self, request, project_id, template_id):
        serializer = TaskStatusTemplateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(save_template(request.user, project_id, serializer.validated_data, template_id))


class TaskDetailView(ProjectApiView):
    serializer_class = TaskEditSerializer

    def get(self, request, project_id, task_id):
        return Response(detail_context(request.user, project_id, task_id))

    def patch(self, request, project_id, task_id):
        serializer = TaskEditSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        task = None
        if "state_code" in data or "estado_id" in data:
            state_data = {
                "reason": data.pop("reason", ""),
            }
            if "state_code" in data:
                state_data["state_code"] = data.pop("state_code")
            if "estado_id" in data:
                state_data["estado_id"] = data.pop("estado_id")
            task = change_task_state(request.user, project_id, task_id, state_data)
        if data:
            task = edit_task(request.user, project_id, task_id, data)
        elif task is None:
            task = task_for_user(request.user, project_for_user(request.user, project_id), task_id)
        snapshot = task_snapshot(task, task.project, request.user)
        if hasattr(task, "calendar_receipt"):
            snapshot["calendar_receipt"] = task.calendar_receipt
        return Response(snapshot)

    def delete(self, request, project_id, task_id):
        delete_task(request.user, project_id, task_id)
        return Response(status=204)


class TaskTitleView(ProjectApiView):
    serializer_class = TaskTitleSerializer

    def patch(self, request, project_id, task_id):
        serializer = TaskTitleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = edit_task(request.user, project_id, task_id, {"name": serializer.validated_data["name"]})
        return Response(task_snapshot(task, task.project, request.user))


class TaskDescriptionView(ProjectApiView):
    serializer_class = TaskDescriptionSerializer

    def patch(self, request, project_id, task_id):
        serializer = TaskDescriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = edit_task(request.user, project_id, task_id, {"description": serializer.validated_data["description"]})
        return Response(task_snapshot(task, task.project, request.user))


class TaskAssigneesView(ProjectApiView):
    serializer_class = TaskAssigneesSerializer

    def patch(self, request, project_id, task_id):
        serializer = TaskAssigneesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = edit_task(request.user, project_id, task_id, serializer.validated_data)
        return Response(task_snapshot(task, task.project, request.user))


class TaskDatesView(ProjectApiView):
    serializer_class = TaskDatesSerializer

    def patch(self, request, project_id, task_id):
        serializer = TaskDatesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = edit_task(request.user, project_id, task_id, serializer.validated_data)
        snapshot = task_snapshot(task, task.project, request.user)
        if hasattr(task, "calendar_receipt"):
            snapshot["calendar_receipt"] = task.calendar_receipt
        return Response(snapshot)


class TaskStateView(ProjectApiView):
    serializer_class = TaskStateSerializer

    def post(self, request, project_id, task_id):
        serializer = TaskStateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = change_task_state(request.user, project_id, task_id, serializer.validated_data)
        return Response(task_snapshot(task, task.project, request.user))

    def patch(self, request, project_id, task_id):
        return self.post(request, project_id, task_id)


class TaskDependenciesView(ProjectApiView):
    permission_classes = [IsAdministrator]
    serializer_class = DependencySerializer

    def post(self, request, project_id, task_id):
        serializer = DependencySerializer(data=request.data, context={"method": request.method})
        serializer.is_valid(raise_exception=True)
        manage_dependency(request.user, project_id, task_id, serializer.validated_data["predecessor_id"], dependency_type=serializer.validated_data.get("dependency_type"), undo_token=serializer.validated_data.get("undo_token"))
        return Response({"detail": "Dependencia agregada"}, status=201)

    def patch(self, request, project_id, task_id):
        serializer = DependencySerializer(data=request.data, context={"method": request.method})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        manage_dependency(request.user, project_id, task_id, data["predecessor_id"],
                          dependency_type=data["dependency_type"], replace=True, expected_type=data["expected_type"])
        return Response({"detail": "Tipo de dependencia actualizado"})

    def delete(self, request, project_id, task_id):
        serializer = DependencySerializer(data=request.data, context={"method": request.method})
        serializer.is_valid(raise_exception=True)
        kind = manage_dependency(request.user, project_id, task_id, serializer.validated_data["predecessor_id"], remove=True)
        token, expires = issue_undo(request.user, project_id, serializer.validated_data["predecessor_id"], task_id, kind)
        return Response(status=204, headers={
            "X-GM-Dependency-Undo": token, "X-GM-Dependency-Undo-Expires": str(expires),
            "Access-Control-Expose-Headers": "X-GM-Dependency-Undo, X-GM-Dependency-Undo-Expires",
        })


class TaskActivityView(ProjectApiView):
    def get(self, request, project_id, task_id):
        return Response(activity_page(request.user, project_id, task_id, cursor_value(request.query_params.get("cursor"))))


class TaskSubtasksView(ProjectApiView):
    def get(self, request, project_id, task_id):
        return Response(subtask_page(request.user, project_id, task_id, cursor_value(request.query_params.get("cursor"))))


class TaskRelationCandidatesView(ProjectApiView):
    def get(self, request, project_id, task_id):
        return Response(relation_candidates(request.user, project_id, task_id, request.query_params))


class TaskRelationsView(ProjectApiView):
    def get(self, request, project_id, task_id):
        return Response(relation_page(request.user, project_id, task_id, cursor_value(request.query_params.get("cursor"))))

    def post(self, request, project_id, task_id):
        serializer = TaskRelationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        manage_relation(request.user, project_id, task_id, serializer.validated_data)
        return Response(status=201)


class TaskRelationView(ProjectApiView):
    def delete(self, request, project_id, task_id, relation_id):
        manage_relation(request.user, project_id, task_id, relation_id=relation_id)
        return Response(status=204)


class MyWorkSummaryView(ProjectApiView):
    @extend_schema(responses={200: MyWorkSummaryResponseSerializer})
    def get(self, request):
        return Response(my_work_summary(request.user))


class MyWorkTasksView(ProjectApiView):
    @extend_schema(parameters=[MyWorkTasksQuerySerializer], responses={200: MyWorkTasksResponseSerializer})
    def get(self, request):
        serializer = MyWorkTasksQuerySerializer(data=request.query_params.dict())
        serializer.is_valid(raise_exception=True)
        return Response(my_work_page(request.user, serializer.validated_data))


class MyWorkUpcomingView(ProjectApiView):
    @extend_schema(parameters=[MyWorkUpcomingQuerySerializer], responses={200: MyWorkUpcomingResponseSerializer})
    def get(self, request):
        serializer = MyWorkUpcomingQuerySerializer(data=request.query_params.dict())
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        return Response(my_work_upcoming(request.user, data["days"], data["limit"]))


class MyWorkPrioritiesView(ProjectApiView):
    @extend_schema(parameters=[MyWorkPrioritiesQuerySerializer], responses={200: MyWorkPrioritiesResponseSerializer})
    def get(self, request):
        serializer = MyWorkPrioritiesQuerySerializer(data=request.query_params.dict())
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        return Response(my_work_priorities(request.user, data["priority"], data["limit"]))


class MyWorkRecentView(ProjectApiView):
    @extend_schema(parameters=[MyWorkRecentQuerySerializer], responses={200: MyWorkRecentResponseSerializer})
    def get(self, request):
        serializer = MyWorkRecentQuerySerializer(data=request.query_params.dict())
        serializer.is_valid(raise_exception=True)
        return Response(my_work_recent(request.user, serializer.validated_data["limit"]))
