from django.db import transaction
from rest_framework.exceptions import NotFound, ValidationError

from ..models import CLOSED_PROJECT_STATES, TaskStatusTemplate
from .access import project_for_user, require_admin
from .audit import audit_actor
from .project_statuses import CATEGORY_DEFAULT_COLORS, CATEGORY_DEFAULT_ICONS, normalize_category


PRESETS = {
    "normal": ("Normal", ["EN PROGRESO"]),
    "kanban": ("Kanban", ["EN PROGRESO", "EN REVISIÓN"]),
    "marketing": ("Marketing", ["CONCEPTO", "EN PROGRESO", "EN EJECUCIÓN", "EN REVISIÓN"]),
    "contenido": ("Contenido", ["LISTO", "REDACTANDO", "APROBACIÓN", "RECHAZADO", "PUBLICADO"]),
    "scrum": ("Scrum", ["PENDIENTE", "EN PROGRESO", "COMPLETADO", "EN REVISIÓN", "ACEPTADO", "RECHAZADO", "BLOQUEADO"]),
}


def preset_templates():
    return [
        {
            "id": key,
            "name": name,
            "preset": True,
            "revision": 1,
            "states": [
                {
                    "name": "ABIERTO",
                    "category": "NO_INICIADO",
                    "color": CATEGORY_DEFAULT_COLORS["NO_INICIADO"],
                    "icono": CATEGORY_DEFAULT_ICONS["NO_INICIADO"],
                },
                *[
                    {
                        "name": state,
                        "category": "ACTIVO",
                        "color": CATEGORY_DEFAULT_COLORS["ACTIVO"],
                        "icono": CATEGORY_DEFAULT_ICONS["ACTIVO"],
                    }
                    for state in active
                ],
                {
                    "name": "CERRADO",
                    "category": "CERRADO",
                    "color": CATEGORY_DEFAULT_COLORS["CERRADO"],
                    "icono": CATEGORY_DEFAULT_ICONS["CERRADO"],
                },
            ],
        }
        for key, (name, active) in PRESETS.items()
    ]


def template_snapshot(template):
    return {
        "id": template.pk,
        "name": template.name,
        "states": template.states,
        "revision": template.revision,
        "preset": False,
    }


def project_templates(user, project_id):
    project = project_for_user(user, project_id)
    return preset_templates() + [
        template_snapshot(item) for item in TaskStatusTemplate.objects.filter(project=project)
    ]


def save_template(user, project_id, data, template_id=None):
    require_admin(user)
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        if project.state_code in CLOSED_PROJECT_STATES:
            raise ValidationError({"detail": "El proyecto está cerrado."})
        if data["name"].casefold() in {name.casefold() for name, _ in PRESETS.values()}:
            raise ValidationError({"name": "Usa un nombre distinto al de las plantillas preestablecidas."})
        if TaskStatusTemplate.objects.filter(project=project, name__iexact=data["name"]).exclude(pk=template_id).exists():
            raise ValidationError({"name": "Ya existe una plantilla con este nombre en el proyecto."})
        if template_id is not None:
            template = TaskStatusTemplate.objects.filter(project=project, pk=template_id).first()
            if template is None:
                raise NotFound("Plantilla no disponible en este proyecto.")
            if data.get("revision") != template.revision:
                raise ValidationError({"revision": "La plantilla cambió. Recarga las plantillas antes de guardar."})
            template.revision += 1
        else:
            if TaskStatusTemplate.objects.filter(project=project).count() >= 100:
                raise ValidationError({"name": "El proyecto admite hasta 100 plantillas."})
            template = TaskStatusTemplate(project=project)
        template.name = data["name"]
        normalized_states = []
        for state in data["states"]:
            category = normalize_category(state.get("category") or state.get("categoria"))
            normalized_states.append(
                {
                    "name": state["name"],
                    "category": category,
                    "color": state.get("color") or CATEGORY_DEFAULT_COLORS[category],
                    "icono": state.get("icono") or CATEGORY_DEFAULT_ICONS[category],
                }
            )
        template.states = normalized_states
        template.save()
        return template_snapshot(template)
