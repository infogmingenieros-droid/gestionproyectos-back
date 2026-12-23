from django.db import transaction
from rest_framework.exceptions import APIException, ValidationError

from .access import project_for_user, require_admin
from .audit import audit_actor
from .project_statuses import (
    CATEGORY_LABELS,
    DEFAULT_PROJECT_STATES,
    build_status_configuration,
    estados_for_project,
    replace_project_estados,
    resolve_project_estado,
    status_configuration_item,
)


STANDARD_NAMES = {"PENDIENTE": "PENDIENTE", "EN_CURSO": "EN CURSO", "COMPLETADA": "CERRADO"}
CATEGORY_NAMES = {
    **CATEGORY_LABELS,
    "not_started": "Por iniciar",
    "active": "Activo",
    "done": "Completado",
    "closed": "Cerrado",
}


class ConfigurationConflict(APIException):
    status_code = 409
    default_detail = {"revision": "La configuración cambió. Vuelve a cargarla antes de guardar."}


def configured_states(project):
    return [status_configuration_item(state) for state in estados_for_project(project)]


def status_configuration(project, user, *, full=True):
    return build_status_configuration(project, user, full=full)


def require_configured_state(project, code):
    estado = resolve_project_estado(project, state_code=code)
    if estado is None:
        raise ValidationError({"state_code": "El estado no está habilitado en este proyecto."})
    return estado


def catalog_states():
    return [
        {
            "code": item["nombre"],
            "name": item["nombre"],
            "category": item["categoria"],
            "color": item["color"],
            "icono": item["icono"],
            "tema": {"color": item["color"], "icono": item["icono"]},
        }
        for item in DEFAULT_PROJECT_STATES
    ]


def configure_task_states(user, project_id, data):
    require_admin(user)
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        previous = status_configuration(project, user)
        if data["revision"] != previous["revision"]:
            raise ConfigurationConflict()
        requested = (
            [dict(item) for item in DEFAULT_PROJECT_STATES]
            if data.get("template") == "standard"
            else [
                {
                    "id": int(item["code"]) if str(item.get("code", "")).isdigit() else item.get("id"),
                    "nombre": item.get("nombre") or item.get("name"),
                    "categoria": item.get("categoria") or item.get("category"),
                    "color": item.get("color"),
                    "icono": item.get("icono"),
                    "orden": index,
                }
                for index, item in enumerate(data.get("states") or [], start=1)
            ]
        )
        replace_project_estados(
            user,
            project_id,
            {"states": requested, "replacements": data.get("replacements") or {}},
        )
        result = status_configuration(project, user)
        from .access import tasks_for_user
        from .presentation import task_snapshots

        result["tasks"] = task_snapshots(
            tasks_for_user(user, project).select_related("responsible", "estado"), project, user
        )
        return result
