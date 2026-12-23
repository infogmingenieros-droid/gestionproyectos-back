from collections.abc import Mapping

from django.utils import timezone
from rest_framework import serializers

from apps.authentication.serializers import StrictSerializer
from apps.pagination import ListQuerySerializer

ACCEPTED_CATEGORIES = ("NO_INICIADO", "ACTIVO", "CERRADO", "not_started", "active", "done", "closed")


class ProjectContributionSerializer(StrictSerializer):
    worker_contribute = serializers.BooleanField(required=True)


class ProjectLifecycleSerializer(StrictSerializer):
    lifecycle_state = serializers.ChoiceField(choices=("available", "assigned", "concluded"))


class ProjectReopenSerializer(StrictSerializer):
    area_id = serializers.IntegerField(min_value=1)


class ProjectFavoriteSerializer(StrictSerializer):
    is_favorite = serializers.BooleanField()


class LabelSerializer(StrictSerializer):
    name = serializers.CharField(max_length=120)
    kind = serializers.ChoiceField(choices=("technical", "nontechnical"))


class InitialTaskStateSerializer(StrictSerializer):
    name = serializers.CharField(max_length=60)
    category = serializers.ChoiceField(choices=ACCEPTED_CATEGORIES)
    color = serializers.CharField(max_length=20, required=False, allow_blank=True)
    icono = serializers.CharField(max_length=50, required=False, allow_blank=True)
    tema_id = serializers.IntegerField(min_value=1, required=False)


class ProjectCreateSerializer(StrictSerializer):
    name = serializers.CharField(max_length=180)
    description = serializers.CharField(max_length=10000, required=False, allow_blank=True, default="")
    end_date = serializers.DateField(required=False, allow_null=True, default=None)
    area_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
        max_length=1,
        error_messages={"empty": "Selecciona un área", "max_length": "Selecciona exactamente un área"},
    )
    mode = serializers.ChoiceField(choices=("available", "assigned"))
    worker_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), default=list, max_length=200)
    worker_contribute = serializers.BooleanField(default=False)
    participant_source = serializers.ChoiceField(choices=("workers", "teams"), default="workers")
    team_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), default=list, max_length=100)
    initial_task_states = InitialTaskStateSerializer(many=True, required=False, allow_empty=False, max_length=50)

    def validate(self, attrs):
        for key in ("area_ids", "worker_ids", "team_ids"):
            if len(attrs[key]) != len(set(attrs[key])):
                raise serializers.ValidationError({key: "No se permiten selecciones duplicadas"})
        if attrs["participant_source"] == "teams" and attrs["worker_ids"] or attrs["participant_source"] == "workers" and attrs["team_ids"]:
            raise serializers.ValidationError({"participant_source": "No envíes selecciones ocultas del otro origen"})
        if attrs["mode"] == "assigned" and not (attrs["worker_ids"] or attrs["team_ids"]):
            raise serializers.ValidationError(
                {"worker_ids": "Selecciona al menos un trabajador para crear con asignados"}
            )
        if attrs["mode"] == "available" and (attrs["worker_ids"] or attrs["team_ids"]):
            raise serializers.ValidationError({"worker_ids": "Publicar por área no asigna participantes"})
        if attrs["end_date"] is not None and attrs["end_date"] < timezone.localdate():
            raise serializers.ValidationError({"end_date": "La fecha final no puede ser anterior al inicio"})
        if "initial_task_states" in attrs:
            names = [item["name"].casefold() for item in attrs["initial_task_states"]]
            if len(names) != len(set(names)):
                raise serializers.ValidationError({"initial_task_states": "No se permiten estados duplicados"})
        return attrs


class ProjectUpdateSerializer(StrictSerializer):
    state_code = serializers.ChoiceField(choices=("PENDIENTE", "EN_CURSO", "COMPLETADO"), required=False)
    name = serializers.CharField(max_length=180, required=False, allow_blank=True)
    description = serializers.CharField(max_length=10000, required=False, allow_blank=True, allow_null=True)
    start_date = serializers.DateField(required=False, allow_null=True)
    end_date = serializers.DateField(required=False, allow_null=True)
    worker_contribute = serializers.BooleanField(required=False)
    area_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=False,
        max_length=1,
        error_messages={"empty": "Selecciona un área", "max_length": "Selecciona exactamente un área"},
    )

    def validate(self, attrs):
        if "state_code" in attrs and len(attrs) > 1:
            raise serializers.ValidationError({"state_code": "Guarda el estado por separado."})
        return attrs


def validate_labels(labels):
    keys = {(item["name"].casefold(), item["kind"]) for item in labels}
    if len(keys) != len(labels):
        raise serializers.ValidationError({"labels": "No se permiten etiquetas duplicadas"})


def validate_assignee_input(attrs, initial):
    ids = attrs.get("responsible_ids")
    if ids is not None:
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError({"responsible_ids": "No se permiten responsables duplicados"})
        if "responsible_id" in initial:
            expected = [] if attrs["responsible_id"] is None else [attrs["responsible_id"]]
            if set(ids) != set(expected):
                raise serializers.ValidationError({"responsible_ids": "Usa solo una forma de indicar los responsables"})


class ProjectMemberRoleSerializer(StrictSerializer):
    role = serializers.ChoiceField(choices=("COLABORADOR", "RESPONSABLE", "REVISOR"))


class TaskScheduleSerializer(StrictSerializer):
    precision = serializers.ChoiceField(choices=("day",))
    start = serializers.CharField(max_length=40)
    end = serializers.CharField(max_length=40, allow_null=True)
    timezone = serializers.ChoiceField(choices=("America/Lima",), default="America/Lima")

    def validate(self, attrs):
        from .services.scheduling import parse_schedule
        parse_schedule(attrs)
        return attrs


class TaskCreateSerializer(StrictSerializer):
    schedule = TaskScheduleSerializer(required=False)
    name = serializers.CharField(max_length=180)
    description = serializers.CharField(max_length=10000, required=False, allow_blank=True, default="")
    state_code = serializers.CharField(max_length=60, required=False)
    estado_id = serializers.IntegerField(min_value=1, required=False)
    priority = serializers.IntegerField(min_value=1, max_value=4, required=False, allow_null=True)
    due_date = serializers.DateField(required=False, allow_null=True)
    start_date = serializers.DateField(required=False)
    responsible_id = serializers.IntegerField(min_value=1, allow_null=True, default=None)
    responsible_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=200)
    parent_id = serializers.IntegerField(min_value=1, allow_null=True, default=None)
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    requirement_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), default=list, max_length=50)
    labels = LabelSerializer(many=True, required=False, default=list, max_length=50)
    specialty_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=50)
    retained_label_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=50)
    def validate(self, attrs):
        if "schedule" in attrs and {"start_date", "due_date"} & attrs.keys():
            raise serializers.ValidationError({"schedule": "Usa una sola representación de calendario por solicitud."})
        validate_assignee_input(attrs, self.initial_data)
        validate_labels(attrs["labels"])
        if len(attrs.get("specialty_ids", [])) != len(set(attrs.get("specialty_ids", []))):
            raise serializers.ValidationError({"specialty_ids": "No se permiten especialidades duplicadas"})
        if len(attrs["requirement_ids"]) != len(set(attrs["requirement_ids"])):
            raise serializers.ValidationError({"requirement_ids": "No se permiten requisitos duplicados"})
        return attrs


class TaskEditSerializer(StrictSerializer):
    schedule = TaskScheduleSerializer(required=False)
    expected_calendar_revision = serializers.IntegerField(min_value=1, max_value=9223372036854775807, required=False)
    calendar_intent_id = serializers.UUIDField(required=False)
    estimated_minutes = serializers.IntegerField(min_value=1, max_value=2147483647, allow_null=True, required=False)
    name = serializers.CharField(max_length=180, required=False)
    description = serializers.CharField(max_length=10000, required=False, allow_blank=True)
    priority = serializers.IntegerField(min_value=1, max_value=4, required=False, allow_null=True)
    due_date = serializers.DateField(required=False, allow_null=True)
    start_date = serializers.DateField(required=False)
    responsible_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    responsible_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=200)
    requirement_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=50)
    labels = LabelSerializer(many=True, required=False, max_length=50)
    specialty_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=50)
    retained_label_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=50)
    state_code = serializers.CharField(max_length=60, required=False)
    estado_id = serializers.IntegerField(min_value=1, required=False)
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        from .services.calendar import validate_calendar_preconditions
        validate_calendar_preconditions(attrs)
        if "schedule" in attrs and {"start_date", "due_date"} & attrs.keys():
            raise serializers.ValidationError({"schedule": "Usa una sola representación de calendario por solicitud."})
        validate_assignee_input(attrs, self.initial_data)
        if not attrs:
            raise serializers.ValidationError({"detail": "Indica los datos que quieres modificar"})
        if "labels" in attrs:
            validate_labels(attrs["labels"])
        for field in ("specialty_ids", "retained_label_ids"):
            if len(attrs.get(field, [])) != len(set(attrs.get(field, []))):
                raise serializers.ValidationError({field: "No se permiten selecciones duplicadas"})
        ids = attrs.get("requirement_ids", [])
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError({"requirement_ids": "No se permiten requisitos duplicados"})
        return attrs


class TaskStateSerializer(StrictSerializer):
    state_code = serializers.CharField(max_length=60, required=False)
    estado_id = serializers.IntegerField(min_value=1, required=False)
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if not attrs.get("state_code") and attrs.get("estado_id") is None:
            raise serializers.ValidationError({"estado_id": "Indica el estado de la actividad."})
        return attrs


class TaskTitleSerializer(StrictSerializer):
    name = serializers.CharField(max_length=180, required=False)
    title = serializers.CharField(max_length=180, required=False)

    def validate(self, attrs):
        value = attrs.get("name") or attrs.get("title")
        if not value or not value.strip():
            raise serializers.ValidationError({"name": "Indica el título de la tarea"})
        return {"name": value.strip()}


class TaskDescriptionSerializer(StrictSerializer):
    description = serializers.CharField(max_length=10000, required=False, allow_blank=True, default="")


class TaskAssigneesSerializer(StrictSerializer):
    responsible_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    responsible_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=200)

    def validate(self, attrs):
        validate_assignee_input(attrs, self.initial_data)
        if not attrs:
            raise serializers.ValidationError({"detail": "Indica el responsable o responsables"})
        return attrs


class TaskDatesSerializer(StrictSerializer):
    start_date = serializers.DateField(required=False, allow_null=True)
    due_date = serializers.DateField(required=False, allow_null=True)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError({"detail": "Indica al menos una fecha"})
        return attrs


class TaskMoveSerializer(TaskStateSerializer):
    mode = serializers.ChoiceField(choices=("state", "hierarchy"), default="state")
    parent_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    before_id = serializers.IntegerField(min_value=1, allow_null=True)
    expected_revision = serializers.CharField(min_length=64, max_length=64)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if attrs["mode"] == "hierarchy" and "parent_id" not in attrs:
            raise serializers.ValidationError({"parent_id": "Indica el padre de destino"})
        if attrs["mode"] == "state" and "parent_id" in attrs:
            raise serializers.ValidationError({"parent_id": "El movimiento por estado conserva el padre"})
        return attrs


class DependencySerializer(StrictSerializer):
    predecessor_id = serializers.IntegerField(min_value=1)
    dependency_type = serializers.ChoiceField(choices=("FS", "SS", "FF", "SF"), required=False)
    undo_token = serializers.CharField(max_length=4096, required=False)
    expected_type = serializers.ChoiceField(choices=("FS", "SS", "FF", "SF"), allow_null=True, required=False)

    def validate(self, attrs):
        method = self.context.get("method", "POST")
        if method != "DELETE" and "dependency_type" not in attrs and "undo_token" not in attrs:
            raise serializers.ValidationError({"dependency_type": "Selecciona FS, SS, FF o SF; las nuevas relaciones requieren tipo explícito."})
        if "undo_token" in attrs and (method != "POST" or "dependency_type" in attrs):
            raise serializers.ValidationError({"undo_token": "Usa la intención de restauración sin cambiar su tipo."})
        if method == "PATCH" and "expected_type" not in attrs:
            raise serializers.ValidationError({"expected_type": "Indica el tipo leído antes de convertir esta relación."})
        return attrs


class TaskRelationSerializer(StrictSerializer):
    target_id = serializers.IntegerField(min_value=1)
    name = serializers.CharField(max_length=70)


class ProyectoEstadoSerializer(StrictSerializer):
    id = serializers.IntegerField(read_only=True)
    proyecto_id = serializers.IntegerField(read_only=True)
    nombre = serializers.CharField(max_length=60)
    categoria = serializers.ChoiceField(choices=("NO_INICIADO", "ACTIVO", "CERRADO"))
    color = serializers.CharField(max_length=20)
    icono = serializers.CharField(max_length=50)
    orden = serializers.IntegerField(min_value=0)
    task_count = serializers.IntegerField(min_value=0, read_only=True, required=False)


class ProyectoEstadoCreateSerializer(StrictSerializer):
    nombre = serializers.CharField(max_length=60)
    categoria = serializers.ChoiceField(choices=ACCEPTED_CATEGORIES)
    color = serializers.CharField(max_length=20, required=False, allow_blank=True)
    icono = serializers.CharField(max_length=50, required=False, allow_blank=True)
    orden = serializers.IntegerField(min_value=0, required=False)


class ProyectoEstadoPatchSerializer(StrictSerializer):
    nombre = serializers.CharField(max_length=60, required=False)
    categoria = serializers.ChoiceField(choices=ACCEPTED_CATEGORIES, required=False)
    color = serializers.CharField(max_length=20, required=False, allow_blank=True)
    icono = serializers.CharField(max_length=50, required=False, allow_blank=True)
    orden = serializers.IntegerField(min_value=0, required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError({"detail": "Indica al menos un campo para actualizar."})
        return attrs


class ProyectoEstadoBulkItemSerializer(StrictSerializer):
    id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    client_key = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    nombre = serializers.CharField(max_length=60)
    categoria = serializers.ChoiceField(choices=ACCEPTED_CATEGORIES)
    color = serializers.CharField(max_length=20, required=False, allow_blank=True)
    icono = serializers.CharField(max_length=50, required=False, allow_blank=True)
    orden = serializers.IntegerField(min_value=0, required=False)


class ProyectoEstadoBulkSerializer(StrictSerializer):
    states = ProyectoEstadoBulkItemSerializer(many=True, allow_empty=False, max_length=50)
    replacements = serializers.DictField(
        child=serializers.CharField(max_length=120),
        required=False,
        default=dict,
    )


class ProyectoEstadoDeleteSerializer(StrictSerializer):
    replacement_estado_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)


class ProjectTaskStatusSerializer(StrictSerializer):
    id = serializers.IntegerField(min_value=1, required=False)
    code = serializers.CharField(max_length=60)
    name = serializers.CharField(max_length=60)
    category = serializers.ChoiceField(choices=ACCEPTED_CATEGORIES, required=False)
    color = serializers.CharField(max_length=20, required=False, allow_blank=True)
    icono = serializers.CharField(max_length=50, required=False, allow_blank=True)
    tema_id = serializers.IntegerField(min_value=1, required=False)
    tema = serializers.DictField(read_only=True)


class StateReassignmentSerializer(StrictSerializer):
    source = serializers.CharField(max_length=60)
    target = serializers.CharField(max_length=60)
    reason = serializers.CharField(max_length=500, allow_blank=True, default="")


class TemplateStateSerializer(StrictSerializer):
    name = serializers.CharField(max_length=60)
    category = serializers.ChoiceField(choices=ACCEPTED_CATEGORIES)
    color = serializers.CharField(max_length=20, required=False, allow_blank=True)
    icono = serializers.CharField(max_length=50, required=False, allow_blank=True)
    tema_id = serializers.IntegerField(min_value=1, required=False)


class TaskStatusTemplateSerializer(StrictSerializer):
    name = serializers.CharField(max_length=70)
    states = TemplateStateSerializer(many=True, max_length=50, allow_empty=True)
    revision = serializers.IntegerField(min_value=1, required=False)

    def validate(self, attrs):
        names = [state["name"].casefold() for state in attrs["states"]]
        if len(names) != len(set(names)):
            raise serializers.ValidationError({"states": "No se permiten nombres duplicados"})
        return attrs


class ProjectTaskConfigurationSerializer(StrictSerializer):
    template = serializers.ChoiceField(choices=("standard", "custom"))
    revision = serializers.CharField(min_length=64, max_length=64)
    states = ProjectTaskStatusSerializer(many=True, required=False, default=list, max_length=50)
    reassignments = StateReassignmentSerializer(many=True, default=list, max_length=50)
    replacements = serializers.DictField(
        child=serializers.CharField(max_length=120),
        required=False,
        default=dict,
    )

    def validate(self, attrs):
        states = attrs["states"]
        if attrs["template"] == "standard" and states:
            raise serializers.ValidationError({"states": "El modelo estándar no acepta estados personalizados"})
        if attrs["template"] == "custom" and not states:
            raise serializers.ValidationError({"states": "Configura al menos un estado"})
        codes = [state["code"] for state in states]
        names = [state["name"].casefold() for state in states]
        if len(codes) != len(set(codes)) or len(names) != len(set(names)):
            raise serializers.ValidationError({"states": "No se permiten códigos ni nombres duplicados"})
        attrs.pop("reassignments", None)
        return attrs


class ProjectListQuerySerializer(ListQuerySerializer):
    project_id = serializers.IntegerField(min_value=1, required=False)
    area_id = serializers.IntegerField(min_value=1, required=False)
    state_code = serializers.CharField(max_length=20, required=False)
    available = serializers.BooleanField(required=False)
    associated = serializers.BooleanField(required=False)


class ProjectMetricsQuerySerializer(StrictSerializer):
    view = serializers.ChoiceField(choices=("all", "charts", "tables"), required=False, default="all")

    def to_internal_value(self, data):
        normalized = dict(data)
        if "mode" in normalized and "view" not in normalized:
            normalized["view"] = normalized["mode"]
        if isinstance(data, Mapping):
            extra = set(data) - set(self.fields) - {"mode"}
            if extra:
                raise serializers.ValidationError({"detail": "La solicitud contiene campos no permitidos"})
        return super().to_internal_value(normalized)


class ChartDatasetSerializer(StrictSerializer):
    label = serializers.CharField(max_length=120)
    data = serializers.ListField(child=serializers.IntegerField(min_value=0))


class ChartSeriesSerializer(StrictSerializer):
    labels = serializers.ListField(child=serializers.CharField(max_length=120))
    datasets = ChartDatasetSerializer(many=True)
    percentages = serializers.ListField(child=serializers.FloatField(), required=False)
    completion_rates = serializers.ListField(child=serializers.FloatField(), required=False)


class ProjectChartsSerializer(StrictSerializer):
    status_distribution = ChartSeriesSerializer()
    category_distribution = ChartSeriesSerializer()
    priority_distribution = ChartSeriesSerializer()
    tasks_by_person = ChartSeriesSerializer()
    completion_by_person = ChartSeriesSerializer()
    timeline = ChartSeriesSerializer()


class StatusTableRowSerializer(StrictSerializer):
    code = serializers.CharField(max_length=50)
    name = serializers.CharField(max_length=100)
    state = serializers.CharField(max_length=100)
    count = serializers.IntegerField(min_value=0)
    percentage = serializers.FloatField()
    percent = serializers.FloatField()


class CategoryTableRowSerializer(StrictSerializer):
    code = serializers.CharField(max_length=50)
    name = serializers.CharField(max_length=100)
    count = serializers.IntegerField(min_value=0)
    percentage = serializers.FloatField()


class PriorityTableRowSerializer(StrictSerializer):
    code = serializers.IntegerField()
    name = serializers.CharField(max_length=50)
    count = serializers.IntegerField(min_value=0)
    percentage = serializers.FloatField()


class PeopleTableRowSerializer(StrictSerializer):
    name = serializers.CharField(max_length=200)
    total = serializers.IntegerField(min_value=0)
    completed = serializers.IntegerField(min_value=0)
    pending = serializers.IntegerField(min_value=0)
    completion_rate = serializers.FloatField()


class TimelineTableRowSerializer(StrictSerializer):
    date = serializers.CharField(max_length=20)
    created = serializers.IntegerField(min_value=0)
    completed = serializers.IntegerField(min_value=0)
    cumulative_created = serializers.IntegerField(min_value=0)
    cumulative_completed = serializers.IntegerField(min_value=0)


class ProjectTablesSerializer(StrictSerializer):
    status = StatusTableRowSerializer(many=True)
    category = CategoryTableRowSerializer(many=True)
    priority = PriorityTableRowSerializer(many=True)
    people = PeopleTableRowSerializer(many=True)
    timeline = TimelineTableRowSerializer(many=True)


class ProjectSummarySerializer(StrictSerializer):
    total_tasks = serializers.IntegerField(min_value=0)
    completed_tasks = serializers.IntegerField(min_value=0)
    in_progress_tasks = serializers.IntegerField(min_value=0)
    not_started_tasks = serializers.IntegerField(min_value=0)
    closed_tasks = serializers.IntegerField(min_value=0)
    overdue_tasks = serializers.IntegerField(min_value=0)
    completion_percent = serializers.FloatField()
    average_progress = serializers.FloatField()
    estimated_minutes_total = serializers.IntegerField(min_value=0)
    estimated_minutes_completed = serializers.IntegerField(min_value=0)


class ProjectMetricsResponseSerializer(StrictSerializer):
    project_id = serializers.IntegerField(min_value=1)
    project_name = serializers.CharField(max_length=200)
    summary = ProjectSummarySerializer()
    charts = ProjectChartsSerializer(required=False)
    tables = ProjectTablesSerializer(required=False)


class MyWorkItemSerializer(StrictSerializer):
    id = serializers.IntegerField()
    name = serializers.CharField(max_length=180)
    project_id = serializers.IntegerField()
    project_name = serializers.CharField(max_length=180)
    state_code = serializers.CharField(max_length=20)
    state_name = serializers.CharField(max_length=70)
    state_category = serializers.CharField(max_length=20, allow_null=True, allow_blank=True)
    priority = serializers.IntegerField(allow_null=True)
    priority_name = serializers.CharField(max_length=20)
    start_date = serializers.DateField(allow_null=True)
    due_date = serializers.DateField(allow_null=True)
    overdue = serializers.BooleanField()
    progress = serializers.FloatField()
    responsible_id = serializers.IntegerField(allow_null=True)
    responsible_name = serializers.CharField(max_length=225, allow_null=True, allow_blank=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class MyWorkCountsSerializer(StrictSerializer):
    total = serializers.IntegerField(min_value=0)
    overdue = serializers.IntegerField(min_value=0)
    due_today = serializers.IntegerField(min_value=0)
    due_week = serializers.IntegerField(min_value=0)
    not_started = serializers.IntegerField(min_value=0)
    active = serializers.IntegerField(min_value=0)
    done = serializers.IntegerField(min_value=0)
    closed = serializers.IntegerField(min_value=0)


class MyWorkPriorityCountSerializer(StrictSerializer):
    code = serializers.IntegerField()
    name = serializers.CharField(max_length=20)
    total = serializers.IntegerField(min_value=0)
    pending = serializers.IntegerField(min_value=0)


class MyWorkSummaryResponseSerializer(StrictSerializer):
    counts = MyWorkCountsSerializer()
    priorities = MyWorkPriorityCountSerializer(many=True)
    recent = MyWorkItemSerializer(many=True)
    priority_tasks = MyWorkItemSerializer(many=True)


class MyWorkTasksQuerySerializer(ListQuerySerializer):
    primary_priorities = serializers.BooleanField(required=False)
    project_id = serializers.IntegerField(min_value=1, required=False)
    priority = serializers.IntegerField(min_value=1, max_value=4, required=False)
    state_category = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")
    due = serializers.ChoiceField(
        choices=("any", "overdue", "today", "today_overdue", "week", "none"), required=False, default="any"
    )

    def validate_state_category(self, value):
        codes = [code for code in value.split(",") if code]
        if not codes:
            return None
        if len(codes) > len(ACCEPTED_CATEGORIES) or len(set(codes)) != len(codes) or any(
            code not in ACCEPTED_CATEGORIES for code in codes
        ):
            raise serializers.ValidationError("Selecciona categorías válidas sin duplicados")
        return codes


class MyWorkTasksResponseSerializer(StrictSerializer):
    results = MyWorkItemSerializer(many=True)
    total = serializers.IntegerField(min_value=0)
    cursor = serializers.CharField()
    next_cursor = serializers.CharField(allow_null=True, allow_blank=True)


class MyWorkUpcomingQuerySerializer(StrictSerializer):
    days = serializers.IntegerField(min_value=1, max_value=90, required=False, default=14)
    limit = serializers.IntegerField(min_value=1, max_value=100, required=False, default=30)


class MyWorkRangeSerializer(StrictSerializer):
    start = serializers.DateField()
    end = serializers.DateField()


class MyWorkUpcomingResponseSerializer(StrictSerializer):
    range = MyWorkRangeSerializer()
    overdue = MyWorkItemSerializer(many=True)
    upcoming = MyWorkItemSerializer(many=True)


class MyWorkPrioritiesQuerySerializer(StrictSerializer):
    priority = serializers.CharField(max_length=20, required=False, allow_blank=True, default="1,2")
    limit = serializers.IntegerField(min_value=1, max_value=50, required=False, default=20)

    def validate_priority(self, value):
        codes = [code for code in value.split(",") if code]
        if not codes:
            return [1, 2]
        try:
            parsed = [int(code) for code in codes]
        except ValueError:
            raise serializers.ValidationError("Selecciona prioridades válidas") from None
        if len(parsed) > 4 or len(set(parsed)) != len(parsed) or any(code not in (1, 2, 3, 4) for code in parsed):
            raise serializers.ValidationError("Selecciona prioridades válidas sin duplicados")
        return parsed


class MyWorkPrioritiesResponseSerializer(StrictSerializer):
    tasks = MyWorkItemSerializer(many=True)


class MyWorkRecentQuerySerializer(StrictSerializer):
    limit = serializers.IntegerField(min_value=1, max_value=50, required=False, default=20)


class MyWorkRecentResponseSerializer(StrictSerializer):
    tasks = MyWorkItemSerializer(many=True)
