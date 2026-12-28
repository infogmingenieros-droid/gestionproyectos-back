from pathlib import Path

from django.db import migrations, models

SQL_DIR = Path(__file__).resolve().parents[2] / "authentication" / "migrations" / "sql"


def apply_mysql_schema(schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("DROP VIEW IF EXISTS v_trabajador_area_autorizada")
        cursor.execute("DROP VIEW IF EXISTS v_disponibilidad_actual")

        cursor.execute(
            """
            SELECT CONSTRAINT_NAME
            FROM information_schema.TABLE_CONSTRAINTS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'trabajador'
              AND CONSTRAINT_NAME = 'ck_trabajador_alcance'
              AND CONSTRAINT_TYPE = 'CHECK'
            """
        )
        if cursor.fetchone():
            cursor.execute("ALTER TABLE trabajador DROP CHECK ck_trabajador_alcance")

        cursor.execute(
            """
            SELECT CONSTRAINT_NAME
            FROM information_schema.KEY_COLUMN_USAGE
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'trabajador'
              AND COLUMN_NAME = 'area_id'
              AND REFERENCED_TABLE_NAME IS NOT NULL
            """
        )
        for (constraint_name,) in cursor.fetchall():
            cursor.execute(f"ALTER TABLE trabajador DROP FOREIGN KEY `{constraint_name}`")

        cursor.execute(
            """
            SELECT COLUMN_NAME
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'trabajador'
              AND COLUMN_NAME = 'area_id'
            """
        )
        if cursor.fetchone():
            cursor.execute("ALTER TABLE trabajador DROP COLUMN area_id")

        cursor.execute(
            """
            SELECT COLUMN_NAME
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'trabajador'
              AND COLUMN_NAME = 'todas_las_areas'
            """
        )
        if cursor.fetchone():
            cursor.execute("ALTER TABLE trabajador DROP COLUMN todas_las_areas")

        cursor.execute(
            """
            SELECT COLUMN_NAME
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'trabajador'
              AND COLUMN_NAME = 'codigo'
            """
        )
        if cursor.fetchone():
            cursor.execute("ALTER TABLE trabajador DROP COLUMN codigo")

        cursor.execute((SQL_DIR / "v_trabajador_area_autorizada.sql").read_text(encoding="utf-8"))
        cursor.execute((SQL_DIR / "v_disponibilidad_actual.sql").read_text(encoding="utf-8"))


def revert_mysql_schema(schema_editor):
    raise RuntimeError("Migracion irreversible: esquema de trabajador multi-area")


def forwards(apps, schema_editor):
    if schema_editor.connection.vendor == "mysql":
        apply_mysql_schema(schema_editor)


def backwards(apps, schema_editor):
    if schema_editor.connection.vendor == "mysql":
        revert_mysql_schema(schema_editor)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("workers", "0003_backfill_worker_areas"),
        ("organization", "0001_initial"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(forwards, backwards)],
            state_operations=[
                migrations.RemoveField(
                    model_name="worker",
                    name="area",
                ),
                migrations.RemoveField(
                    model_name="worker",
                    name="all_areas",
                ),
                migrations.RemoveField(
                    model_name="worker",
                    name="code",
                ),
                migrations.AlterField(
                    model_name="workerarea",
                    name="worker",
                    field=models.ForeignKey(
                        db_column="trabajador_id",
                        db_constraint=False,
                        on_delete=models.CASCADE,
                        related_name="area_memberships",
                        to="workers.worker",
                    ),
                ),
                migrations.AlterField(
                    model_name="workerarea",
                    name="area",
                    field=models.ForeignKey(
                        db_column="area_id",
                        db_constraint=False,
                        on_delete=models.DO_NOTHING,
                        related_name="worker_memberships",
                        to="organization.area",
                    ),
                ),
            ],
        ),
    ]
