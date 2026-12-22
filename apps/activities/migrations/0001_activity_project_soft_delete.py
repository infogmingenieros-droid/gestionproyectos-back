from django.db import migrations


def add_soft_delete_columns(apps, schema_editor):
    if schema_editor.connection.vendor != "mysql":
        raise RuntimeError("El soft delete de actividades y proyectos requiere MySQL.")
    with schema_editor.connection.cursor() as cursor:
        for table, column in (("actividad", "archivada"), ("proyecto", "archivado")):
            cursor.execute(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
                [table, column],
            )
            if not cursor.fetchone()[0]:
                cursor.execute(f"ALTER TABLE `{table}` ADD COLUMN `{column}` BOOLEAN NOT NULL DEFAULT 0")
        cursor.execute("UPDATE proyecto SET archivado = 1 WHERE estado_codigo = 'ARCHIVADO'")


class Migration(migrations.Migration):
    atomic = False

    dependencies = [("proyectos", "0035_remove_obsolete_status_models")]

    operations = [
        migrations.RunPython(add_soft_delete_columns, reverse_code=None),
        migrations.RunSQL("DROP TABLE IF EXISTS proyecto_estado_actividad", reverse_sql=None),
    ]
