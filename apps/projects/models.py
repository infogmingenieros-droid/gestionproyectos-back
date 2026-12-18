import hashlib
import json

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.organization.models import Area, Specialty
from apps.teams.models import Team
from apps.workers.models import Worker


PROJECT_STATES = ("PENDIENTE", "EN_CURSO", "COMPLETADO", "INCONCLUSO", "ARCHIVADO")
OPEN_PROJECT_STATES = ("PENDIENTE", "EN_CURSO")
CLOSED_PROJECT_STATES = ("COMPLETADO", "INCONCLUSO", "ARCHIVADO")


class TaskState(models.Model):
    code = models.CharField(primary_key=True, max_length=20, db_column="codigo")
    name = models.CharField(max_length=70, db_column="nombre")
    terminal = models.BooleanField(default=False)

    class Meta:
        managed = False
        db_table = "estado_actividad"


class TaskTransition(models.Model):
    pk = models.CompositePrimaryKey("source", "target")
    source = models.CharField(max_length=20, db_column="origen")
    target = models.CharField(max_length=20, db_column="destino")
    supervision_required = models.BooleanField(default=False, db_column="requiere_supervision")
    reason_required = models.BooleanField(default=False, db_column="requiere_motivo")

    class Meta:
        managed = False
        db_table = "transicion_actividad"


class Project(models.Model):
    id = models.BigAutoField(primary_key=True)
    code = models.CharField(max_length=40, unique=True, db_column="codigo")
    name = models.CharField(max_length=180, db_column="nombre")
    description = models.TextField(null=True, db_column="descripcion")
    area = models.ForeignKey(Area, db_column="area_id", on_delete=models.DO_NOTHING)
    state_code = models.CharField(max_length=20, default="PENDIENTE", db_column="estado_codigo")
    start_date = models.DateField(null=True, db_column="fecha_inicio")
    end_date = models.DateField(null=True, db_column="fecha_fin")
    available = models.BooleanField(default=False, db_column="disponible_por_area")
    worker_edit = models.BooleanField(default=False, db_column="trabajador_edita_tareas")
    worker_state = models.BooleanField(default=False, db_column="trabajador_cambia_estado")
    worker_create = models.BooleanField(default=False, db_column="trabajador_crea_tareas")
    created_by = models.ForeignKey(
        Worker, db_column="creado_por", on_delete=models.DO_NOTHING, default=4, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now, db_column="creado_en")
    updated_at = models.DateTimeField(default=timezone.now, db_column="actualizado_en")

    class Meta:
        managed = False
        db_table = "proyecto"


class ProjectFavorite(models.Model):
    added_at = models.DateTimeField(default=timezone.now)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, db_constraint=False, db_column="usuario_id"
    )
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, db_constraint=False, db_column="proyecto_id"
    )

    class Meta:
        db_table = "proyecto_favorito"
        constraints = [
            models.UniqueConstraint(fields=["user", "project"], name="uq_proyecto_favorito_usuario")
        ]


class ProjectMember(models.Model):
    pk = models.CompositePrimaryKey("project_id", "worker_id")
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_column="proyecto_id")
    worker = models.ForeignKey(Worker, on_delete=models.DO_NOTHING, db_column="trabajador_id")
    project_role = models.CharField(max_length=20, default="COLABORADOR", db_column="rol_proyecto")
    active = models.BooleanField(default=True, db_column="activo")

    class Meta:
        managed = False
        db_table = "proyecto_miembro"


class ProjectTeam(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, db_constraint=False, db_column="proyecto_id")
    team = models.ForeignKey(Team, on_delete=models.PROTECT, db_constraint=False, db_column="equipo_id")

    class Meta:
        db_table = "proyecto_equipo"
        constraints = [models.UniqueConstraint(fields=["project", "team"], name="uq_proyecto_equipo")]


class Task(models.Model):
    id = models.BigAutoField(primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_column="proyecto_id")
    parent = models.ForeignKey("self", null=True, on_delete=models.DO_NOTHING, db_column="padre_id")
    name = models.CharField(max_length=180, db_column="nombre")
    description = models.TextField(null=True, blank=True, db_column="descripcion")
    responsible = models.ForeignKey(Worker, null=True, on_delete=models.DO_NOTHING, db_column="responsable_id")
    state_code = models.CharField(max_length=20, db_column="estado_codigo")
    priority = models.PositiveSmallIntegerField(null=True, default=3, db_column="prioridad")
    start_date = models.DateField(null=True, db_column="fecha_inicio")
    due_date = models.DateField(null=True, db_column="fecha_fin")
    estimated_minutes = models.PositiveIntegerField(null=True, blank=True, db_column="duracion_estimada_minutos")
    progress = models.DecimalField(max_digits=5, decimal_places=2, default=0, db_column="avance")
    created_at = models.DateTimeField(default=timezone.now, db_column="creado_en")
    updated_at = models.DateTimeField(default=timezone.now, db_column="actualizado_en")

    @property
    def calendar_revision(self):
        # The schema has no revision column: the update timestamp is the revision.
        # Second precision (MySQL rounds the fractional part), so two saves in the
        # same second share a revision.
        return int(self.updated_at.timestamp() + 0.5) * 1_000_000

    @property
    def quick_revision(self):
        values = [self.updated_at.isoformat(), self.name, self.description,
                  self.state_code, self.priority, self.responsible_id, self.estimated_minutes]
        return hashlib.sha256(json.dumps(values).encode()).hexdigest()

    class Meta:
        managed = False
        db_table = "actividad"


class TaskAssignee(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, db_constraint=False, db_column="actividad_id")
    worker = models.ForeignKey(Worker, on_delete=models.DO_NOTHING, db_constraint=False, db_column="trabajador_id")

    class Meta:
        db_table = "actividad_responsable_adicional"
        constraints = [models.UniqueConstraint(fields=["task", "worker"], name="uq_actividad_responsable_adicional")]


class TaskOrder(models.Model):
    task = models.OneToOneField(Task, primary_key=True, on_delete=models.CASCADE, db_constraint=False, db_column="actividad_id", related_name="manual_order")
    position = models.DecimalField(max_digits=38, decimal_places=18, db_column="posicion")

    class Meta:
        db_table = "actividad_orden"


class TaskRelation(models.Model):
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_constraint=False, db_column="proyecto_id")
    left_task = models.ForeignKey(Task, on_delete=models.DO_NOTHING, db_constraint=False, related_name="relations_left")
    right_task = models.ForeignKey(Task, on_delete=models.DO_NOTHING, db_constraint=False, related_name="relations_right")
    name = models.CharField(max_length=70)
    name_key = models.CharField(max_length=210)

    class Meta:
        db_table = "actividad_relacion"
        constraints = [
            models.UniqueConstraint(fields=["project", "left_task", "right_task", "name_key"], name="uq_actividad_relacion"),
            models.CheckConstraint(condition=models.Q(left_task_id__lt=models.F("right_task_id")), name="ck_relacion_distinta"),
        ]


class TaskActivity(models.Model):
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_constraint=False, db_column="proyecto_id")
    task = models.ForeignKey(Task, on_delete=models.DO_NOTHING, db_constraint=False, db_column="actividad_id")
    operation_id = models.CharField(max_length=36, db_column="operacion_id")
    actor_id = models.PositiveBigIntegerField(db_column="autor_id")
    actor_name = models.CharField(max_length=225, db_column="autor_nombre")
    action = models.CharField(max_length=32, db_column="accion")
    field = models.CharField(max_length=32, blank=True, default="", db_column="campo")
    old_value = models.JSONField(null=True, db_column="valor_anterior")
    new_value = models.JSONField(null=True, db_column="valor_nuevo")
    related_task_id = models.PositiveBigIntegerField(null=True, db_column="actividad_relacionada_id")
    created_at = models.DateTimeField(default=timezone.now, db_column="creado_en")

    class Meta:
        db_table = "actividad_historial"
        indexes = [models.Index(fields=["task", "operation_id", "id"], name="ix_historial_operacion")]


class TaskDependency(models.Model):
    dependency_type = models.CharField(max_length=2, null=True, db_column="tipo")
    pk = models.CompositePrimaryKey("project_id", "predecessor_id", "successor_id")
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_column="proyecto_id")
    predecessor = models.ForeignKey(
        Task, related_name="outgoing_dependencies", on_delete=models.DO_NOTHING, db_column="predecesora_id"
    )
    successor = models.ForeignKey(
        Task, related_name="incoming_dependencies", on_delete=models.DO_NOTHING, db_column="sucesora_id"
    )

    class Meta:
        managed = False
        db_table = "dependencia_actividad"


class ProjectRequirement(models.Model):
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_constraint=False, db_column="proyecto_id")
    name = models.CharField(max_length=120, db_column="nombre")
    kind = models.CharField(max_length=20, db_column="clase")

    class Meta:
        db_table = "proyecto_requisito"
        constraints = [models.UniqueConstraint(fields=["project", "name", "kind"], name="uq_proyecto_requisito")]


class Tema(models.Model):
    id = models.BigAutoField(primary_key=True)
    color = models.CharField(max_length=20, db_column="color")
    icono = models.CharField(max_length=50, db_column="icono")

    class Meta:
        db_table = "tema"


class ProjectTaskStatus(models.Model):
    pk = models.CompositePrimaryKey("project_id", "code")
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_constraint=False, db_column="proyecto_id")
    code = models.CharField(max_length=20, db_column="estado_codigo")
    name = models.CharField(max_length=70, db_column="nombre")
    position = models.PositiveSmallIntegerField(db_column="orden")
    category = models.CharField(max_length=20, default="active", db_column="categoria")
    tema = models.ForeignKey(Tema, on_delete=models.DO_NOTHING, db_constraint=False, db_column="tema_id", default=1)

    class Meta:
        db_table = "proyecto_estado_actividad"
        ordering = ["position", "code"]
        constraints = [
            models.UniqueConstraint(fields=["project", "name"], name="uq_proyecto_estado_nombre"),
            models.UniqueConstraint(fields=["project", "position"], name="uq_proyecto_estado_orden"),
        ]


class TaskStateDefinition(models.Model):
    code = models.CharField(primary_key=True, max_length=20, db_column="estado_codigo")
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_constraint=False, db_column="proyecto_id")
    category = models.CharField(max_length=20, db_column="categoria")

    class Meta:
        db_table = "estado_actividad_definicion"


class TaskStatusTemplate(models.Model):
    project = models.ForeignKey(Project, on_delete=models.DO_NOTHING, db_constraint=False, db_column="proyecto_id")
    name = models.CharField(max_length=70, db_column="nombre")
    states = models.JSONField(db_column="estados")
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "proyecto_plantilla_estados"
        constraints = [models.UniqueConstraint(fields=["project", "name"], name="uq_proyecto_plantilla_nombre")]
        ordering = ["name", "id"]


class TaskLabel(models.Model):
    task = models.ForeignKey(Task, on_delete=models.DO_NOTHING, db_constraint=False, db_column="actividad_id")
    requirement = models.ForeignKey(
        ProjectRequirement, null=True, on_delete=models.DO_NOTHING, db_column="requisito_id"
    )
    name = models.CharField(max_length=120, db_column="nombre")
    kind = models.CharField(max_length=20, db_column="clase")
    specialty = models.ForeignKey(Specialty, null=True, blank=True, on_delete=models.PROTECT, db_constraint=False, db_column="especialidad_id")

    class Meta:
        db_table = "actividad_etiqueta"
        constraints = [models.UniqueConstraint(fields=["task", "name", "kind"], name="uq_actividad_etiqueta")]


class TaskCalendarIntent(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.DO_NOTHING, db_constraint=False)
    task = models.ForeignKey(Task, on_delete=models.DO_NOTHING, db_constraint=False)
    operation = models.CharField(max_length=32, default="calendar_patch")
    key = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    expected_revision = models.PositiveBigIntegerField()
    applied_revision = models.PositiveBigIntegerField(null=True)
    status = models.CharField(max_length=12, default="pending")
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "actividad_calendario_intento"
        constraints = [models.UniqueConstraint(fields=["actor", "task", "operation", "key"], name="uq_calendario_intento")]
        indexes = [models.Index(fields=["expires_at", "status"], name="ix_calendario_caducidad")]


class TaskFavorite(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, db_constraint=False)
    task = models.ForeignKey(Task, on_delete=models.CASCADE, db_constraint=False)
    added_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "task"], name="uq_task_favorite_user")]


class RelationOption(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, db_constraint=False)
    name = models.CharField(max_length=70)
    name_key = models.CharField(max_length=210)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "name_key"], name="uq_project_relation_option")]


class QuickTaskOperation(models.Model):
    id = models.UUIDField(primary_key=True)
    task = models.ForeignKey(Task, on_delete=models.CASCADE, db_constraint=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, db_constraint=False)
    action = models.CharField(max_length=12)
    before = models.JSONField()
    revision = models.CharField(max_length=100)
    expires = models.DateTimeField(db_index=True)
    undone = models.BooleanField(default=False)
