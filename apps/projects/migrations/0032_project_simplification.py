import re
from importlib import import_module
from pathlib import Path

from django.db import migrations, models

helpers = import_module("apps.authentication.migrations.0004_global_admin_sql_policy")
SQL_DIR = Path(__file__).parent / "sql"
PROCEDURE = "sp_cambiar_estado_proyecto"
ARCHIVED_FILTER = "`p`.`archivado` = 0"
OPEN_FILTER = "`p`.`estado_codigo` <> 'ARCHIVADO'"
STATE_JOIN = re.compile(r" join `estado_proyecto` `ep` on\(\(\(.*?\)\)\)\)")
ARCHIVED_VIEWS = {
    "v_actividad_hoja",
    "v_avance_proyecto",
    "v_disponibilidad_actual",
    "v_candidatos_publicacion",
    "v_seguimiento_actividad",
}
STATE_JOIN_VIEWS = {"v_disponibilidad_actual", "v_candidatos_publicacion"}
PAREN_FIXES = {
    "v_disponibilidad_actual": ("from (((`asignacion_proyecto`", "from ((`asignacion_proyecto`"),
    "v_candidatos_publicacion": ("from ((((`publicacion_proyecto`", "from (((`publicacion_proyecto`"),
}
VIEWS = (
    "v_actividad_hoja",
    "v_avance_individual",
    "v_avance_proyecto",
    "v_disponibilidad_actual",
    "v_candidatos_publicacion",
    "v_seguimiento_actividad",
)
FOREIGN_KEYS = ("fk_proyecto_16", "fk_proyecto_17", "fk_proyecto_18", "fk_proyecto_equipo")
CHECKS = ("ck_proyecto_booleanos", "ck_proyecto_prioridad")
COLUMNS = ("motivo_cambio", "prioridad", "confidencial", "equipo_id", "tipo_codigo", "cliente_id", "archivado")
TABLES = ("transicion_proyecto", "estado_proyecto", "tipo_proyecto", "cliente")
STATE_VALUES = (
    ("BORRADOR", "PENDIENTE"),
    ("PLANIFICADO", "PENDIENTE"),
    ("PAUSADO", "EN_CURSO"),
    ("FINALIZADO", "COMPLETADO"),
    ("CANCELADO", "INCONCLUSO"),
)


def constraint_names(cursor, kind):
    cursor.execute(
        "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='proyecto' AND CONSTRAINT_TYPE=%s",
        [kind],
    )
    return {row[0] for row in cursor.fetchall()}


def column_names(cursor):
    cursor.execute(
        "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='proyecto'"
    )
    return {row[0] for row in cursor.fetchall()}


def rewrite_view(name, statement):
    if name in ARCHIVED_VIEWS and statement.count(ARCHIVED_FILTER) != 1:
        raise RuntimeError(f"La vista {name} no tiene el filtro de archivado revisado")
    if name in STATE_JOIN_VIEWS and len(STATE_JOIN.findall(statement)) != 1:
        raise RuntimeError(f"La vista {name} no tiene el cruce de estados revisado")
    if name in PAREN_FIXES:
        current, replacement = PAREN_FIXES[name]
        if statement.count(current) != 1:
            raise RuntimeError(f"La estructura de {name} cambio; revisar la migracion")
        statement = statement.replace(current, replacement)
    statement = STATE_JOIN.sub("", statement).replace(ARCHIVED_FILTER, OPEN_FILTER)
    if ARCHIVED_FILTER in statement or "estado_proyecto" in statement:
        raise RuntimeError(f"La vista {name} sigue referenciando el esquema anterior")
    return statement


def rebuild_views(cursor):
    cursor.execute("SELECT TABLE_NAME FROM information_schema.VIEWS WHERE TABLE_SCHEMA=DATABASE()")
    installed = {row[0] for row in cursor.fetchall()}
    for name in VIEWS:
        if name not in installed:
            continue
        cursor.execute(f"SHOW CREATE VIEW `{name}`")
        statement = cursor.fetchone()[1]
        if OPEN_FILTER in statement:
            continue
        statement = rewrite_view(name, statement)
        cursor.execute(statement.replace("CREATE ", "CREATE OR REPLACE ", 1))


def reinstall_procedure(cursor):
    cursor.execute(
        "SELECT COUNT(*) FROM information_schema.ROUTINES "
        "WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_TYPE='PROCEDURE' AND ROUTINE_NAME=%s",
        [PROCEDURE],
    )
    installed = cursor.fetchone()[0]
    metadata = helpers.read_definition(cursor, "PROCEDURE", PROCEDURE) if installed else None
    source = (SQL_DIR / f"{PROCEDURE}.0032.sql").read_text(encoding="utf-8")
    helpers.recreate(cursor, PROCEDURE, source, metadata)


def simplify_project_schema(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "mysql":
        raise RuntimeError("La simplificacion de proyectos requiere MySQL.")
    mapping = " ".join(f"WHEN '{origin}' THEN '{target}'" for origin, target in STATE_VALUES)
    with connection.cursor() as cursor:
        columns = column_names(cursor)
        foreign_keys = constraint_names(cursor, "FOREIGN KEY")
        checks = constraint_names(cursor, "CHECK")
        drops = [f"DROP FOREIGN KEY `{name}`" for name in FOREIGN_KEYS if name in foreign_keys]
        drops += [f"DROP CHECK `{name}`" for name in CHECKS if name in checks]
        if drops:
            cursor.execute(f"ALTER TABLE proyecto {', '.join(drops)}")
        cursor.execute(f"UPDATE proyecto SET estado_codigo = CASE estado_codigo {mapping} ELSE estado_codigo END")
        rebuild_views(cursor)
        reinstall_procedure(cursor)
        removals = [f"DROP COLUMN `{name}`" for name in COLUMNS if name in columns]
        if removals:
            cursor.execute(f"ALTER TABLE proyecto {', '.join(removals)}")
        changes = [
            "MODIFY creado_en datetime NOT NULL DEFAULT (utc_timestamp())",
            "MODIFY actualizado_en datetime NOT NULL DEFAULT (utc_timestamp())",
            "MODIFY estado_codigo varchar(20) NOT NULL DEFAULT 'PENDIENTE'",
        ]
        if "creado_por" not in columns:
            changes += [
                "ADD COLUMN creado_por bigint unsigned NOT NULL DEFAULT 4",
                "ADD CONSTRAINT ck_proyecto_estado_codigo CHECK "
                "(estado_codigo IN ('PENDIENTE','EN_CURSO','COMPLETADO','INCONCLUSO','ARCHIVADO'))",
                "ADD CONSTRAINT fk_proyecto_creador FOREIGN KEY (creado_por) REFERENCES trabajador (id)",
            ]
        cursor.execute(f"ALTER TABLE proyecto {', '.join(changes)}")
        for table in TABLES:
            cursor.execute(f"DROP TABLE IF EXISTS `{table}`")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("proyectos", "0031_task_schema_align")]
    operations = [
        migrations.RunPython(simplify_project_schema),
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                migrations.AlterField(
                    model_name="project",
                    name="state_code",
                    field=models.CharField(db_column="estado_codigo", default="PENDIENTE", max_length=20),
                ),
                migrations.AddField(
                    model_name="project",
                    name="created_by",
                    field=models.ForeignKey(
                        db_column="creado_por",
                        default=4,
                        on_delete=models.DO_NOTHING,
                        related_name="+",
                        to="workers.worker",
                    ),
                ),
                migrations.RemoveField(model_name="project", name="type_code"),
                migrations.RemoveField(model_name="project", name="priority"),
                migrations.RemoveField(model_name="project", name="confidential"),
                migrations.RemoveField(model_name="project", name="archived"),
                migrations.DeleteModel(name="ProjectType"),
                migrations.DeleteModel(name="ProjectState"),
            ],
        ),
    ]