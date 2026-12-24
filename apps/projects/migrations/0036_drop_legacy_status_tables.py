from django.db import migrations

LEGACY_TABLES = (
    "fase",
    "registro_tiempo",
    "estado_actividad_definicion",
    "tema",
    "estado_actividad",
)
LEGACY_VIEW = "v_seguimiento_actividad"


def drop_legacy_status_schema(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "mysql":
        return
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT TABLE_NAME, CONSTRAINT_NAME "
            "FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = DATABASE() AND REFERENCED_TABLE_NAME = 'estado_actividad' "
            "AND CONSTRAINT_NAME <> 'PRIMARY'"
        )
        for table, constraint in cursor.fetchall():
            cursor.execute(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{constraint}`")
        cursor.execute(f"DROP VIEW IF EXISTS `{LEGACY_VIEW}`")
        for table in LEGACY_TABLES:
            cursor.execute(f"DROP TABLE IF EXISTS `{table}`")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("proyectos", "0035_remove_obsolete_status_models")]
    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(drop_legacy_status_schema)],
            state_operations=[
                migrations.DeleteModel(name="TaskState"),
                migrations.DeleteModel(name="TaskTransition"),
                migrations.DeleteModel(name="Tema"),
            ],
        )
    ]
