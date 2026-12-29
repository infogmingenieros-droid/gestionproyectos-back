from django.db.models import Exists, OuterRef
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

from apps.workers.models import Worker

from .models import AuthToken
from .services.eligibility import account_eligible
from .tokens import InvalidToken, decode_token, digest_token


class AccessTokenAuthentication(BaseAuthentication):
    def authenticate_header(self, request):
        return "Bearer"

    def authenticate(self, request):
        header = request.headers.get("Authorization", "")
        if not header:
            return None
        if not header.startswith("Bearer "):
            raise AuthenticationFailed("El formato de autenticación no es válido.")
        try:
            claims = decode_token(header[7:], "access")
            token = header[7:]
            user = (
                Worker.objects.annotate(
                    token_valid=Exists(
                        AuthToken.objects.filter(
                            user_id=OuterRef("pk"),
                            purpose="access",
                            digest=digest_token(token),
                            consumed_at__isnull=True,
                            expires_at__gt=timezone.now(),
                        )
                    ),
                )
                .get(pk=int(claims["sub"]))
            )
        except (InvalidToken, Worker.DoesNotExist, ValueError):
            raise AuthenticationFailed("La sesión no es válida o ya expiró.") from None
        if not user.token_valid:
            raise AuthenticationFailed("La sesión no es válida o ya expiró.")
        if not account_eligible(user):
            raise AuthenticationFailed("Tu cuenta no tiene acceso autorizado.")
        return user, claims


class IsAdministrator(BasePermission):
    message = "No tienes permisos para realizar esta acción."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.global_role == "ADMINISTRADOR")


