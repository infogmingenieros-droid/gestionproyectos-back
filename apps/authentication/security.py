import hashlib
import hmac

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed, Throttled
from rest_framework.permissions import BasePermission

from apps.workers.models import Worker

from .models import AuthThrottle, AuthToken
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
                Worker.objects.select_related("area")
                .annotate(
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


DAILY_SEND_LIMIT = 5


def _quota_key(scope, account):
    source = f"send:{scope}:{account}"
    return hmac.new(settings.SECRET_KEY.encode(), source.encode(), hashlib.sha256).hexdigest()


def consume_send_quota(scope, account):
    key = _quota_key(scope, account)
    now = timezone.now()
    day = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    with transaction.atomic():
        record, _ = AuthThrottle.objects.select_for_update().get_or_create(
            key=key, defaults={"window_started_at": day}
        )
        if record.window_started_at < day:
            record.failures = 0
            record.window_started_at = day
        if record.failures >= DAILY_SEND_LIMIT:
            raise Throttled(
                detail="Se alcanzó el límite de 5 envíos diarios para esta cuenta. Intenta mañana o pide al administrador que revise el acceso.",
            )
        record.failures += 1
        record.blocked_until = None
        record.save(update_fields=["failures", "window_started_at", "blocked_until"])
