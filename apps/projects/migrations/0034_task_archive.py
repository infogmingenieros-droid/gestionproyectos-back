from django.db import migrations, models


def ensure_archive_column(apps, schema_editor):
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        columns = connection.introspection.get_table_description(cursor, "actividad")
    if not any(column.name == "archivada" for column in columns):
        schema_editor.execute("ALTER TABLE actividad ADD COLUMN archivada BOOLEAN NOT NULL DEFAULT 0")


class Migration(migrations.Migration):
    atomic = False
    dependencies = (("proyectos", "0033_remove_project_code"),)
    operations = (
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(ensure_archive_column)],
            state_operations=[
                migrations.AddField("task", "archived", models.BooleanField(default=False, db_column="archivada")),
            ],
        ),
    )
