from django.db import migrations


class Migration(migrations.Migration):
    dependencies = (("proyectos", "0034_task_archive"),)
    operations = (migrations.DeleteModel(name="QuickTaskOperation"),)
