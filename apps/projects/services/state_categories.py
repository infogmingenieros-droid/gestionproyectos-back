from ..models import TaskState
from .project_statuses import (
    CATEGORIES,
    LEGACY_CODE_CATEGORY,
    category_to_state_code,
    estados_for_project,
)


LEGACY_CATEGORIES = LEGACY_CODE_CATEGORY
DEFAULT_TEMA_IDS = {"NO_INICIADO": 6, "ACTIVO": 2, "CERRADO": 1}
LEGACY_TEMA_IDS = {
    "PENDIENTE": 6,
    "EN_CURSO": 2,
    "COMPLETADA": 1,
    "CANCELADA": 3,
    "BLOQUEADA": 3,
    "EN_REVISION": 4,
    "OBSERVADA": 4,
}
LEGACY_COLORS = LEGACY_TEMA_IDS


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


def transition_policy(source, target, rules, legacy):
    if source == target:
        return None
    return legacy.get((rules.get(source, source), rules.get(target, target)))


def task_category_rules(project):
    configured = {
        state.nombre: state.categoria
        for state in estados_for_project(project)
    }
    terminal = dict(TaskState.objects.values_list("code", "terminal"))
    result = {}
    for code in set(configured) | set(terminal):
        if code in configured:
            result[code] = configured[code]
        else:
            result[code] = "CERRADO" if terminal.get(code) else "ACTIVO"
    return result
