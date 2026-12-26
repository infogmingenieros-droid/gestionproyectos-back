from django.db import DatabaseError, IntegrityError
from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler


DEFAULT_TITLES = {
    status.HTTP_400_BAD_REQUEST: "Solicitud no válida",
    status.HTTP_401_UNAUTHORIZED: "No autenticado",
    status.HTTP_403_FORBIDDEN: "Acceso denegado",
    status.HTTP_404_NOT_FOUND: "Recurso no encontrado",
    status.HTTP_405_METHOD_NOT_ALLOWED: "Método no permitido",
    status.HTTP_409_CONFLICT: "Conflicto de operación",
    status.HTTP_422_UNPROCESSABLE_ENTITY: "Datos no procesables",
    status.HTTP_429_TOO_MANY_REQUESTS: "Demasiadas solicitudes",
    status.HTTP_500_INTERNAL_SERVER_ERROR: "Error del servidor",
    status.HTTP_503_SERVICE_UNAVAILABLE: "Servicio no disponible",
}

DEFAULT_CODES = {
    status.HTTP_400_BAD_REQUEST: "validation_error",
    status.HTTP_401_UNAUTHORIZED: "not_authenticated",
    status.HTTP_403_FORBIDDEN: "permission_denied",
    status.HTTP_404_NOT_FOUND: "not_found",
    status.HTTP_405_METHOD_NOT_ALLOWED: "method_not_allowed",
    status.HTTP_409_CONFLICT: "conflict",
    status.HTTP_422_UNPROCESSABLE_ENTITY: "unprocessable_entity",
    status.HTTP_429_TOO_MANY_REQUESTS: "throttled",
    status.HTTP_500_INTERNAL_SERVER_ERROR: "internal_error",
    status.HTTP_503_SERVICE_UNAVAILABLE: "service_unavailable",
}


class ApiErrorSerializer(serializers.Serializer):
    title = serializers.CharField()
    message = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    timestamp = serializers.DateTimeField()
    code = serializers.CharField()


class DomainConflictError(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "La operación entra en conflicto con el estado actual."
    default_code = "conflict"

    def __init__(self, detail=None, code=None, title=None):
        super().__init__(detail=detail, code=code)
        self.title = title or DEFAULT_TITLES[self.status_code]


def _extract_message(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return " ".join(part for item in value if (part := _extract_message(item)))
    if isinstance(value, dict):
        if "detail" in value:
            return _extract_message(value["detail"])
        if "message" in value:
            return _extract_message(value["message"])
        return " ".join(part for item in value.values() if (part := _extract_message(item)))
    return str(value).strip() if value is not None else ""


def format_api_error(status_code, message=None, *, title=None, code=None):
    resolved_title = title or DEFAULT_TITLES.get(status_code, "Error en la solicitud")
    resolved_code = code or DEFAULT_CODES.get(status_code, "error")
    resolved_message = message.strip() if isinstance(message, str) and message.strip() else ""
    data = {
        "title": resolved_title,
        "timestamp": timezone.now(),
        "code": resolved_code,
    }
    if resolved_message:
        if not title and len(resolved_message) <= 90:
            data["title"] = resolved_message
        else:
            data["message"] = resolved_message
    result = ApiErrorSerializer(data).data
    if result.get("message") in (None, ""):
        result.pop("message", None)
    return result


def api_exception_handler(exc, context):
    if isinstance(exc, DatabaseError):
        is_conflict = isinstance(exc, IntegrityError) or bool(exc.args and exc.args[0] == 1644)
        http_status = status.HTTP_409_CONFLICT if is_conflict else status.HTTP_503_SERVICE_UNAVAILABLE
        title = "Conflicto de datos" if is_conflict else "Servicio no disponible"
        message = (
            "La operación incumple una restricción de integridad de datos."
            if is_conflict
            else "No se pudo completar la operación por un problema temporal de base de datos. Intenta nuevamente."
        )
        return Response(
            format_api_error(
                http_status,
                message,
                title=title,
                code="database_conflict" if is_conflict else "database_unavailable",
            ),
            status=http_status,
        )

    response = drf_exception_handler(exc, context)
    if response is None:
        if isinstance(exc, Http404):
            return Response(
                format_api_error(status.HTTP_404_NOT_FOUND, "Recurso no encontrado."),
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(
            format_api_error(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                "Ocurrió un error interno inesperado.",
                title="Error del servidor",
            ),
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    data = response.data
    raw_code = exc.get_codes() if hasattr(exc, "get_codes") else None
    code = raw_code if isinstance(raw_code, str) and raw_code else getattr(exc, "default_code", None)
    title = getattr(exc, "title", None)
    if isinstance(data, dict):
        if isinstance(data.get("code"), str) and data["code"]:
            code = data["code"]
        if isinstance(data.get("title"), str) and data["title"]:
            title = data["title"]

    formatted = format_api_error(
        response.status_code,
        _extract_message(data),
        title=title,
        code=code,
    )
    if isinstance(data, dict):
        for key, value in data.items():
            if key in {"account_id", "delivery_status"} and key not in formatted:
                formatted[key] = value
    response.data = formatted
    return response
