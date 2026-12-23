from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("proyectos", "0034_project_estado_clickup"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name="ProjectTaskStatus"),
                migrations.DeleteModel(name="TaskStateDefinition"),
            ],
            database_operations=[],
        ),
    ]
