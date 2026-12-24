from pathlib import Path

from django.db import migrations

VIEW_SQL = (Path(__file__).resolve().parents[2] / "authentication" / "migrations" / "sql" / "v_disponibilidad_actual.sql").read_text(encoding="utf-8-sig")
DROP_TABLE = "ausencia"


def drop_ausencia(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "mysql":
        return
    with connection.cursor() as cursor:
        cursor.execute(VIEW_SQL.replace("CREATE SQL SECURITY", "CREATE OR REPLACE SQL SECURITY", 1))
        cursor.execute(f"DROP TABLE IF EXISTS `{DROP_TABLE}`")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("proyectos", "0036_drop_legacy_status_tables")]
    operations = [migrations.RunPython(drop_ausencia)]


