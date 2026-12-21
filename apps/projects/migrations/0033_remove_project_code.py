from django.db import migrations


PROCEDURE = "sp_cambiar_estado_proyecto"
VIEW = "v_avance_proyecto"
VIEW_SQL = (
    "CREATE OR REPLACE ALGORITHM=UNDEFINED SQL SECURITY DEFINER VIEW `v_avance_proyecto` AS "
    "select `p`.`id` AS `proyecto_id`,"
    "`p`.`nombre` AS `nombre`,"
    "`p`.`estado_codigo` AS `estado_codigo`,"
    "count(`h`.`id`) AS `hojas_evaluables`,"
    "coalesce(sum((case when (`h`.`estado_codigo` = 'COMPLETADA') then 1 else 0 end)),0) AS `hojas_completadas`,"
    "round(avg(`h`.`avance`),2) AS `avance_porcentaje` "
    "from (`proyecto` `p` left join `v_actividad_hoja` `h` "
    "on(((`h`.`proyecto_id` = `p`.`id`) and (`h`.`estado_codigo` <> 'CANCELADA')))) "
    "where (`p`.`estado_codigo` <> 'ARCHIVADO') "
    "group by `p`.`id`,`p`.`nombre`,`p`.`estado_codigo`"
)


def remove_legacy_project_code(apps, schema_editor):
    if schema_editor.connection.vendor != "mysql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"DROP PROCEDURE IF EXISTS `{PROCEDURE}`")
        cursor.execute(VIEW_SQL)
        cursor.execute("ALTER TABLE proyecto DROP COLUMN codigo")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("proyectos", "0032_project_simplification")]
    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(remove_legacy_project_code)],
            state_operations=[migrations.RemoveField(model_name="project", name="code")],
        )
    ]
