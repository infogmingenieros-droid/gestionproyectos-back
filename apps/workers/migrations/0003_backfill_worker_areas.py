from django.db import migrations


def backfill_worker_areas(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        if schema_editor.connection.vendor == "mysql":
            cursor.execute(
                """
                INSERT IGNORE INTO trabajador_area (trabajador_id, area_id)
                SELECT t.id, a.id
                FROM trabajador t
                JOIN area a ON a.activa = 1
                WHERE t.rol <> 'ADMINISTRADOR' AND t.todas_las_areas = 1
                """
            )
            cursor.execute(
                """
                INSERT IGNORE INTO trabajador_area (trabajador_id, area_id)
                SELECT t.id, t.area_id
                FROM trabajador t
                WHERE t.rol <> 'ADMINISTRADOR'
                  AND t.todas_las_areas = 0
                  AND t.area_id IS NOT NULL
                """
            )
        else:
            cursor.execute(
                """
                INSERT OR IGNORE INTO trabajador_area (trabajador_id, area_id)
                SELECT t.id, a.id
                FROM trabajador t
                JOIN area a ON a.activa = 1
                WHERE t.rol <> 'ADMINISTRADOR' AND t.todas_las_areas = 1
                """
            )
            cursor.execute(
                """
                INSERT OR IGNORE INTO trabajador_area (trabajador_id, area_id)
                SELECT t.id, t.area_id
                FROM trabajador t
                WHERE t.rol <> 'ADMINISTRADOR'
                  AND t.todas_las_areas = 0
                  AND t.area_id IS NOT NULL
                """
            )


class Migration(migrations.Migration):
    dependencies = [
        ("workers", "0002_normalize_worker_user"),
    ]

    operations = [
        migrations.RunPython(backfill_worker_areas, migrations.RunPython.noop),
    ]
