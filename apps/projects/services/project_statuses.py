import hashlib
import json
import uuid

from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from apps.exceptions import DomainConflictError

from ..models import CLOSED_PROJECT_STATES, ProyectoEstado, Task
from .access import project_for_user, require_admin
from .audit import audit_actor
from .lifecycle import editable_project


CATEGORIES = ("NO_INICIADO", "ACTIVO", "CERRADO")

CATEGORY_LABELS = {
    "NO_INICIADO": "Por iniciar",
    "ACTIVO": "Activo",
    "CERRADO": "Cerrado",
}

CATEGORY_DEFAULT_COLORS = {
    "NO_INICIADO": "#6b7280",
    "ACTIVO": "#0284c7",
    "CERRADO": "#16a34a",
}

CATEGORY_DEFAULT_ICONS = {
    "NO_INICIADO": "circle-dashed",
    "ACTIVO": "circle-half",
    "CERRADO": "check",
}

CATEGORY_TO_STATE_CODE = {
    "NO_INICIADO": "PENDIENTE",
    "ACTIVO": "EN_CURSO",
    "CERRADO": "COMPLETADA",
}

LEGACY_CATEGORY_MAP = {
    "not_started": "NO_INICIADO",
    "active": "ACTIVO",
    "done": "CERRADO",
    "closed": "CERRADO",
    "NO_INICIADO": "NO_INICIADO",
    "ACTIVO": "ACTIVO",
    "CERRADO": "CERRADO",
}

LEGACY_CODE_CATEGORY = {
    "PENDIENTE": "NO_INICIADO",
    "EN_CURSO": "ACTIVO",
    "EN_REVISION": "ACTIVO",
    "OBSERVADA": "ACTIVO",
    "BLOQUEADA": "ACTIVO",
    "COMPLETADA": "CERRADO",
    "CANCELADA": "CERRADO",
}

DEFAULT_PROJECT_STATES = (
    {"nombre": "Pendiente", "categoria": "NO_INICIADO", "color": "#6b7280", "icono": "circle-dashed", "orden": 1},
    {"nombre": "En proceso", "categoria": "ACTIVO", "color": "#0284c7", "icono": "circle-half", "orden": 2},
    {"nombre": "Completado", "categoria": "CERRADO", "color": "#16a34a", "icono": "check", "orden": 3},
)


def normalize_category(value):
    mapped = LEGACY_CATEGORY_MAP.get(str(value or "").strip())
    if mapped is None:
        raise ValidationError({"categoria": "Selecciona una categoría válida: Por iniciar, Activo o Cerrado."})
    return mapped


def category_to_state_code(categoria):
    return CATEGORY_TO_STATE_CODE.get(categoria, "EN_CURSO")


def status_payload(state, task_count=None):
    payload = {
        "id": state.pk,
        "proyecto_id": state.project_id,
        "nombre": state.nombre,
        "categoria": state.categoria,
        "color": state.color,
        "icono": state.icono,
        "orden": state.orden,
    }
    if task_count is not None:
        payload["task_count"] = task_count
    return payload


def status_configuration_item(state):
    return {
        "id": state.pk,
        "code": str(state.pk),
        "name": state.nombre,
        "nombre": state.nombre,
        "category": state.categoria,
        "categoria": state.categoria,
        "color": state.color,
        "icono": state.icono,
        "orden": state.orden,
        "tema_id": state.pk,
        "tema": {"id": state.pk, "color": state.color, "icono": state.icono},
    }


def _clean_text(value, field, label, max_length, default=None):
    text = " ".join(str(value or "").split()) if field == "nombre" else str(value or "").strip()
    if not text:
        if default is not None:
            return default
        raise ValidationError({field: f"El campo {label} es obligatorio."})
    if len(text) > max_length:
        raise ValidationError({field: f"El campo {label} admite hasta {max_length} caracteres."})
    return text


def _project_estado_queryset(project_id, *, include_usage=False):
    queryset = ProyectoEstado.objects.filter(project_id=project_id)
    if include_usage:
        queryset = queryset.annotate(task_count=Count("actividades"))
    return queryset.order_by("orden", "id")


def estados_for_project(project):
    prefetched = getattr(project, "_prefetched_objects_cache", {})
    if "estados" in prefetched:
        return sorted(prefetched["estados"], key=lambda state: (state.orden, state.pk))
    return list(_project_estado_queryset(project.pk))


def list_project_estados(user, project_id, *, include_usage=True):
    project_for_user(user, project_id)
    rows = _project_estado_queryset(project_id, include_usage=include_usage)
    return [
        status_payload(state, task_count=getattr(state, "task_count", None) if include_usage else None)
        for state in rows
    ]


def create_default_estados(project, initial_states=None):
    if not initial_states:
        return ProyectoEstado.objects.bulk_create([ProyectoEstado(project=project, **item) for item in DEFAULT_PROJECT_STATES])

    to_create = []
    seen = set()
    for index, item in enumerate(initial_states, start=1):
        nombre = _clean_text(item.get("nombre") or item.get("name"), "nombre", "nombre", 60)
        key = nombre.casefold()
        if key in seen:
            raise ValidationError({"initial_task_states": "No se permiten estados duplicados."})
        seen.add(key)
        categoria = normalize_category(item.get("categoria") or item.get("category"))
        to_create.append(
            ProyectoEstado(
                project=project,
                nombre=nombre,
                categoria=categoria,
                color=_clean_text(item.get("color"), "color", "color", 20, CATEGORY_DEFAULT_COLORS[categoria]),
                icono=_clean_text(item.get("icono"), "icono", "icono", 50, CATEGORY_DEFAULT_ICONS[categoria]),
                orden=index,
            )
        )
    if not set(CATEGORIES) <= {item.categoria for item in to_create}:
        raise ValidationError({"initial_task_states": "Incluye al menos un estado en Por iniciar, Activo y Cerrado."})
    return ProyectoEstado.objects.bulk_create(to_create)


def resolve_project_estado(project, estado_id=None, state_code=None):
    if estado_id is not None:
        estado = ProyectoEstado.objects.filter(pk=estado_id, project_id=project.pk).first()
        if estado is None:
            raise ValidationError({"estado_id": "El estado no pertenece a este proyecto."})
        return estado
    if state_code is None or str(state_code).strip() == "":
        return None
    raw = str(state_code).strip()
    states = estados_for_project(project)
    if raw.isdigit():
        match = next((state for state in states if state.pk == int(raw)), None)
        if match is not None:
            return match
    lowered = raw.casefold()
    match = next((state for state in states if state.nombre.casefold() == lowered), None)
    if match is not None:
        return match
    fallback_category = LEGACY_CODE_CATEGORY.get(raw.upper())
    if fallback_category:
        return next((state for state in states if state.categoria == fallback_category), None)
    return None


def default_initial_estado(project):
    states = estados_for_project(project)
    if not states:
        raise ValidationError({"estado_id": "El proyecto no tiene estados configurados."})
    return next((state for state in states if state.categoria == "NO_INICIADO"), states[0])


def _sync_tasks_to_estado(project_id, source_estado_id, old_category, target_estado):
    updates = {"state_code": category_to_state_code(target_estado.categoria), "updated_at": timezone.now()}
    if target_estado.pk != source_estado_id:
        updates["estado_id"] = target_estado.pk
    if target_estado.categoria == "CERRADO":
        updates["progress"] = 100
    elif target_estado.categoria == "NO_INICIADO" or old_category == "CERRADO":
        updates["progress"] = 0
    queryset = Task.objects.filter(project_id=project_id, estado_id=source_estado_id)
    if target_estado.pk == source_estado_id and "progress" not in updates:
        queryset = queryset.exclude(state_code=updates["state_code"])
    queryset.update(**updates)


def create_project_estado(user, project_id, data):
    require_admin(user)
    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)
        nombre = _clean_text(data.get("nombre"), "nombre", "nombre", 60)
        categoria = normalize_category(data.get("categoria"))
        if ProyectoEstado.objects.filter(project_id=project.pk, nombre__iexact=nombre).exists():
            raise ValidationError({"nombre": "Ya existe un estado con este nombre en el proyecto."})
        last_order = (
            ProyectoEstado.objects.filter(project_id=project.pk).aggregate(max_order=Max("orden"))["max_order"] or 0
        )
        estado = ProyectoEstado.objects.create(
            project=project,
            nombre=nombre,
            categoria=categoria,
            color=_clean_text(data.get("color"), "color", "color", 20, CATEGORY_DEFAULT_COLORS[categoria]),
            icono=_clean_text(data.get("icono"), "icono", "icono", 50, CATEGORY_DEFAULT_ICONS[categoria]),
            orden=last_order + 1 if data.get("orden") is None else int(data["orden"]),
        )
    return status_payload(estado, task_count=0)


def update_project_estado(user, estado_id, data):
    require_admin(user)
    with audit_actor(user), transaction.atomic():
        estado = ProyectoEstado.objects.select_for_update().filter(pk=estado_id).first()
        if estado is None:
            raise NotFound("Estado no disponible.")
        project = project_for_user(user, estado.project_id, lock=True)
        editable_project(project)
        updates = []
        old_category = estado.categoria
        if "nombre" in data:
            nombre = _clean_text(data["nombre"], "nombre", "nombre", 60)
            if ProyectoEstado.objects.filter(project_id=project.pk, nombre__iexact=nombre).exclude(pk=estado.pk).exists():
                raise ValidationError({"nombre": "Ya existe un estado con este nombre en el proyecto."})
            if nombre != estado.nombre:
                estado.nombre = nombre
                updates.append("nombre")
        if "categoria" in data:
            new_category = normalize_category(data["categoria"])
            if new_category != estado.categoria:
                if not ProyectoEstado.objects.filter(project_id=project.pk, categoria=estado.categoria).exclude(pk=estado.pk).exists():
                    raise ValidationError({"categoria": f"Conserva al menos un estado en {CATEGORY_LABELS[estado.categoria]}."})
                estado.categoria = new_category
                updates.append("categoria")
        for field, max_len, defaults in (
            ("color", 20, CATEGORY_DEFAULT_COLORS),
            ("icono", 50, CATEGORY_DEFAULT_ICONS),
        ):
            if field in data:
                cleaned = _clean_text(data[field], field, field, max_len, defaults[estado.categoria])
                if cleaned != getattr(estado, field):
                    setattr(estado, field, cleaned)
                    updates.append(field)
        if "orden" in data and int(data["orden"]) != estado.orden:
            estado.orden = int(data["orden"])
            updates.append("orden")
        if updates:
            estado.save(update_fields=updates)
            if "categoria" in updates:
                _sync_tasks_to_estado(project.pk, estado.pk, old_category, estado)
        task_count = Task.objects.filter(project_id=project.pk, estado_id=estado.pk).count()
    return status_payload(estado, task_count=task_count)


def delete_project_estado(user, estado_id, replacement_estado_id=None):
    require_admin(user)
    with audit_actor(user), transaction.atomic():
        estado = ProyectoEstado.objects.select_for_update().filter(pk=estado_id).first()
        if estado is None:
            raise NotFound("Estado no disponible.")
        project = project_for_user(user, estado.project_id, lock=True)
        editable_project(project)
        if not ProyectoEstado.objects.filter(project_id=project.pk, categoria=estado.categoria).exclude(pk=estado.pk).exists():
            raise ValidationError({"categoria": f"Conserva al menos un estado en {CATEGORY_LABELS[estado.categoria]}."})
        task_count = Task.objects.filter(project_id=project.pk, estado_id=estado.pk).count()
        if task_count > 0:
            if replacement_estado_id is None:
                raise DomainConflictError(
                    detail=f"El estado «{estado.nombre}» tiene {task_count} tarea(s) asignada(s). Reasígnalas antes de eliminarlo.",
                    code="status_in_use",
                    title="Estado en uso",
                )
            replacement = (
                ProyectoEstado.objects.select_for_update()
                .filter(pk=replacement_estado_id, project_id=project.pk)
                .exclude(pk=estado.pk)
                .first()
            )
            if replacement is None:
                raise ValidationError({"replacement_estado_id": "Selecciona un estado de destino válido de este proyecto."})
            _sync_tasks_to_estado(project.pk, estado.pk, estado.categoria, replacement)
        estado.delete()


def replace_project_estados(user, project_id, data):
    require_admin(user)
    raw_states = data.get("states") or []
    replacements = data.get("replacements") or {}
    if not raw_states:
        raise ValidationError({"states": "Configura al menos un estado para el proyecto."})

    with audit_actor(user), transaction.atomic():
        project = project_for_user(user, project_id, lock=True)
        editable_project(project)

        existing = {
            state.pk: state
            for state in ProyectoEstado.objects.select_for_update().filter(project_id=project.pk)
        }
        usage = dict(
            Task.objects.filter(project_id=project.pk)
            .values("estado_id")
            .annotate(total=Count("id"))
            .values_list("estado_id", "total")
        )

        normalized = []
        seen_names = set()
        seen_ids = set()
        for index, item in enumerate(raw_states, start=1):
            nombre = _clean_text(item.get("nombre") or item.get("name"), "nombre", "nombre", 60)
            name_key = nombre.casefold()
            if name_key in seen_names:
                raise ValidationError({"states": f"El estado «{nombre}» está duplicado."})
            seen_names.add(name_key)

            raw_id = item.get("id")
            state_id = None
            if raw_id is not None:
                try:
                    state_id = int(raw_id)
                except (TypeError, ValueError):
                    raise ValidationError({"states": "Identificador de estado no válido."}) from None
                if state_id not in existing or state_id in seen_ids:
                    raise ValidationError({"states": "Los estados enviados no corresponden al proyecto o están repetidos."})
                seen_ids.add(state_id)

            categoria = normalize_category(item.get("categoria") or item.get("category"))
            normalized.append(
                {
                    "id": state_id,
                    "client_key": str(item.get("client_key") or "").strip(),
                    "nombre": nombre,
                    "categoria": categoria,
                    "color": _clean_text(item.get("color"), "color", "color", 20, CATEGORY_DEFAULT_COLORS[categoria]),
                    "icono": _clean_text(item.get("icono"), "icono", "icono", 50, CATEGORY_DEFAULT_ICONS[categoria]),
                    "orden": int(item["orden"]) if item.get("orden") is not None else index,
                }
            )

        missing = [CATEGORY_LABELS[cat] for cat in CATEGORIES if cat not in {item["categoria"] for item in normalized}]
        if missing:
            raise ValidationError({"states": f"Incluye al menos un estado en: {', '.join(missing)}."})

        kept_ids = {item["id"] for item in normalized if item["id"] is not None}
        removed_states = [state for pk, state in existing.items() if pk not in kept_ids]
        affected_removed = [state for state in removed_states if usage.get(state.pk, 0) > 0]
        unmapped = [state.nombre for state in affected_removed if not str(replacements.get(str(state.pk)) or "").strip()]
        if unmapped:
            raise DomainConflictError(
                detail=f"Indica a qué estado mover las tareas de: {', '.join(unmapped)}.",
                code="status_reassignment_required",
                title="Reasignación de tareas requerida",
            )

        old_categories = {pk: state.categoria for pk, state in existing.items()}
        for item in normalized:
            if item["id"] is not None and existing[item["id"]].nombre != item["nombre"]:
                temp_name = f"__tmp_{item['id']}_{uuid.uuid4().hex[:8]}"
                ProyectoEstado.objects.filter(pk=item["id"]).update(nombre=temp_name)
                existing[item["id"]].nombre = temp_name

        saved_by_id, saved_by_key, saved_by_name = {}, {}, {}
        for item in normalized:
            if item["id"] is not None:
                state = existing[item["id"]]
                old_category = old_categories[state.pk]
                state.nombre = item["nombre"]
                state.categoria = item["categoria"]
                state.color = item["color"]
                state.icono = item["icono"]
                state.orden = item["orden"]
                state.save(update_fields=["nombre", "categoria", "color", "icono", "orden"])
                if state.categoria != old_category:
                    _sync_tasks_to_estado(project.pk, state.pk, old_category, state)
            else:
                state = ProyectoEstado.objects.create(
                    project=project,
                    nombre=item["nombre"],
                    categoria=item["categoria"],
                    color=item["color"],
                    icono=item["icono"],
                    orden=item["orden"],
                )
            saved_by_id[state.pk] = state
            if item["client_key"]:
                saved_by_key[item["client_key"]] = state
            saved_by_name[state.nombre.casefold()] = state

        for old_state in affected_removed:
            target_ref = str(replacements[str(old_state.pk)]).strip()
            target = (
                (saved_by_id.get(int(target_ref)) if target_ref.isdigit() else None)
                or saved_by_key.get(target_ref)
                or saved_by_name.get(target_ref.casefold())
            )
            if target is None:
                raise ValidationError(
                    {"replacements": f"El estado de destino para «{old_state.nombre}» no existe en la nueva configuración."}
                )
            _sync_tasks_to_estado(project.pk, old_state.pk, old_state.categoria, target)

        if removed_states:
            ProyectoEstado.objects.filter(project_id=project.pk, pk__in=[s.pk for s in removed_states]).delete()

        refreshed = _project_estado_queryset(project.pk, include_usage=True)
        return [status_payload(state, task_count=getattr(state, "task_count", 0)) for state in refreshed]


def build_status_configuration(project, user, *, full=True):
    states = list(_project_estado_queryset(project.pk, include_usage=full and user.global_role == "ADMINISTRADOR"))
    items = [status_configuration_item(state) for state in states]
    default_signature = [(item["nombre"].casefold(), item["categoria"]) for item in DEFAULT_PROJECT_STATES]
    current_signature = [(state.nombre.strip().casefold(), state.categoria) for state in states]
    template = "standard" if current_signature == default_signature else "custom"
    revision = hashlib.sha256(
        json.dumps(
            [template, [(s.pk, s.nombre, s.categoria, s.color, s.icono, s.orden) for s in states]],
            ensure_ascii=True,
        ).encode()
    ).hexdigest()
    usage = (
        {str(state.pk): getattr(state, "task_count", 0) for state in states}
        if full and user.global_role == "ADMINISTRADOR"
        else {}
    )
    return {
        "template": template,
        "states": items,
        "available_states": items,
        "revision": revision,
        "usage": usage,
        "can_configure": user.global_role == "ADMINISTRADOR" and project.state_code not in CLOSED_PROJECT_STATES,
    }
