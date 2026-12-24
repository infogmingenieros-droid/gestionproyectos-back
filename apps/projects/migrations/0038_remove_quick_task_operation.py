from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = (
        ("proyectos", "0035_remove_obsolete_status_models"),
        ("activities", "0001_activity_project_soft_delete"),
    )
    operations = (
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField("task", "archived", models.BooleanField(default=False, db_column="archivada")),
                migrations.AddField("project", "archived", models.BooleanField(default=False, db_column="archivado")),
            ],
        ),
        migrations.DeleteModel(name="QuickTaskOperation"),
    )
