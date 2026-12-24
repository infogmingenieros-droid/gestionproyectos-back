from .project_statuses import (
    LEGACY_CODE_CATEGORY,
    category_to_state_code,
    estados_for_project,
)


LEGACY_CATEGORIES = LEGACY_CODE_CATEGORY


def definition_rules(project):
    return {
        state.nombre: category_to_state_code(state.categoria)
        for state in estados_for_project(project)
    }


def state_rule(project, code):
    rules = definition_rules(project)
    if code in rules:
        return rules[code]
    upper = str(code or "").strip().upper()
    if upper in ("PENDIENTE",):
        return "PENDIENTE"
    if upper in ("COMPLETADA", "CERRADO", "CANCELADA"):
        return "COMPLETADA"
    if upper in ("EN_CURSO", "EN_REVISION", "OBSERVADA", "BLOQUEADA"):
        return upper
    return code


