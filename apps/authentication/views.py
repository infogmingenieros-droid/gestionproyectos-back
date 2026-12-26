from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt, csrf_protect, ensure_csrf_cookie
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.exceptions import format_api_error
from apps.pagination import ListQuerySerializer
from apps.workers.models import Worker, WorkerArea
from apps.workers.services.areas import area_summary

from .audit import record_auth_event
from .exceptions import InvalidAuthLinkError, InvalidCredentialsError
from .security import IsAdministrator
from .serializers import (
    AccountListQuerySerializer,
    EmailSerializer,
    InvitationSerializer,
    LoginSerializer,
    MeUpdateSerializer,
    PasswordSerializer,
    TokenSerializer,
)
from .services.accounts import (
    complete_password,
    deliver_invitation,
    link_details,
    register_account,
    request_password_reset,
    validate_link_password,
)
from .services.eligibility import account_eligible
from .services.listings import account_page, recovery_page
from .tokens import InvalidToken, consume_stored, decode_token, issue_access, issue_stored, next_monday_lima


def profile(user):
    return {
        "id": user.pk,
        "name": f"{user.first_names} {user.last_names}".strip(),
        "first_names": user.first_names,
        "last_names": user.last_names,
        "email": user.email,
        "role": user.global_role,
        "weekly_hours": str(user.weekly_hours),
        "permissions": {
            "manage_accounts": user.global_role == "ADMINISTRADOR",
            "manage_projects": user.global_role == "ADMINISTRADOR",
            "supervise_projects": user.global_role == "ADMINISTRADOR",
        },
        **area_summary(user),
    }


def eligible(user):
    return account_eligible(user)


def cookie_response(payload, refresh_token=None, expires_at=None, clear=False, status_code=200):
    response = JsonResponse(payload, status=status_code)
    if clear:
        response.delete_cookie(settings.AUTH_REFRESH_COOKIE, path="/api/auth/", samesite=settings.AUTH_COOKIE_SAMESITE)
    if refresh_token:
        response.set_cookie(
            settings.AUTH_REFRESH_COOKIE,
            refresh_token,
            expires=expires_at,
            path="/api/auth/",
            httponly=True,
            secure=settings.AUTH_COOKIE_SECURE,
            samesite=settings.AUTH_COOKIE_SAMESITE,
        )
    response["Cache-Control"] = "no-store"
    return response


@ensure_csrf_cookie
def csrf_view(request):
    if request.method != "GET":
        return JsonResponse(format_api_error(405, "Método no permitido."), status=405)
    return JsonResponse({"ok": True, "csrf_token": get_token(request)})


def csrf_failure_view(request, reason=""):
    return JsonResponse(
        format_api_error(
            403,
            "La solicitud requiere cookies habilitadas para validar la protección CSRF. "
            "Permite las cookies del sitio en tu navegador e inténtalo de nuevo.",
            code="csrf_failed",
        ),
        status=403,
    )


def csrf_failure_view(request, reason=""):
    return JsonResponse(
        format_api_error(
            403,
            "La solicitud requiere cookies habilitadas para validar la protección CSRF. "
            "Permite las cookies del sitio en tu navegador e inténtalo de nuevo.",
            code="csrf_failed",
        ),
        status=403,
    )


@method_decorator(csrf_exempt, name="dispatch")
class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = LoginSerializer

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]
        password = serializer.validated_data["password"]
        with transaction.atomic():
            try:
                user = Worker.objects.select_for_update().get(email__iexact=email)
            except (Worker.DoesNotExist, Worker.MultipleObjectsReturned):
                user = None
            if not user or not eligible(user) or not user.check_password(password):
                record_auth_event("login_failed", account_id=email)
                raise InvalidCredentialsError()
            expires_at = next_monday_lima()
            refresh = issue_stored(user, "refresh", expires_at)
            payload = {"access": issue_access(user, expires_at), "user": profile(user)}
        record_auth_event("login_succeeded", account_id=user.pk)
        return cookie_response(payload, refresh, expires_at)


@csrf_protect
def refresh_view(request):
    if request.method != "POST":
        return JsonResponse(format_api_error(405, "Método no permitido."), status=405)
    token = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE, "")
    try:
        claims = decode_token(token, "refresh")
        with transaction.atomic():
            user = Worker.objects.select_for_update().get(pk=int(claims["sub"]))
            _, expires_at = consume_stored(token, "refresh", user=user)
            if not eligible(user):
                raise InvalidToken
            refresh = issue_stored(user, "refresh", expires_at)
            payload = {"access": issue_access(user, expires_at), "user": profile(user)}
    except (InvalidToken, Worker.DoesNotExist):
        return cookie_response(
            format_api_error(
                401,
                "Tu sesión expiró. Inicia sesión nuevamente.",
                title="Sesión expirada",
                code="session_expired",
            ),
            clear=True,
            status_code=401,
        )
    return cookie_response(payload, refresh, expires_at)


@csrf_protect
def logout_view(request):
    if request.method != "POST":
        return JsonResponse(format_api_error(405, "Método no permitido."), status=405)
    token = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE, "")
    try:
        consume_stored(token, "refresh")
    except InvalidToken:
        pass
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Bearer "):
        try:
            consume_stored(authorization[7:], "access")
        except InvalidToken:
            pass
    return cookie_response({"ok": True}, clear=True)

class MeView(APIView):
    serializer_class = MeUpdateSerializer

    def get(self, request):
        return Response(profile(request.user))

    def patch(self, request):
        worker = request.user
        serializer = MeUpdateSerializer(data=request.data, context={"user": worker})
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data
        if not validated:
            return Response(profile(worker))
        update_fields = []
        for field in ("first_names", "last_names", "email", "weekly_hours"):
            if field in validated:
                setattr(worker, field, validated[field])
                update_fields.append(field)
        if "password" in validated:
            worker.set_password(validated["password"])
            update_fields.append("password")
        worker.save(update_fields=update_fields)
        return Response(profile(worker))


class RecoveryRequestView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = EmailSerializer

    def post(self, request):
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(request_password_reset(serializer.validated_data["email"]))


class LinkPreviewView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = TokenSerializer

    def post(self, request, purpose):
        serializer = TokenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            return Response(link_details(serializer.validated_data["token"], purpose))
        except (InvalidToken, Worker.DoesNotExist):
            raise InvalidAuthLinkError() from None


class LinkPasswordValidationView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = PasswordSerializer

    def post(self, request, purpose):
        try:
            validate_link_password(request.data, purpose)
        except (InvalidToken, Worker.DoesNotExist):
            raise InvalidAuthLinkError() from None
        return Response({"valid": True})


class PasswordCompletionView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = PasswordSerializer
    purpose = "activation"

    def post(self, request):
        try:
            complete_password(request.data, self.purpose)
        except (InvalidToken, Worker.DoesNotExist):
            raise InvalidAuthLinkError() from None
        message = (
            "Cuenta activada. Ya puedes iniciar sesión."
            if self.purpose == "activation"
            else "Contraseña actualizada. Inicia sesión nuevamente."
        )
        return Response({"detail": message})


class ActivationView(PasswordCompletionView):
    purpose = "activation"


class ResetView(PasswordCompletionView):
    purpose = "reset"


class AdminAccountsView(APIView):
    permission_classes = [IsAdministrator]

    def get(self, request):
        serializer = AccountListQuerySerializer(data=request.query_params.dict())
        serializer.is_valid(raise_exception=True)
        return Response(account_page(request.user, serializer.validated_data))


class AdminInviteView(APIView):
    permission_classes = [IsAdministrator]
    serializer_class = InvitationSerializer

    def post(self, request):
        serializer = InvitationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = register_account(serializer.validated_data, request.user)
        if user.global_role != "ADMINISTRADOR" and not WorkerArea.objects.filter(worker=user, area__active=True).exists():
            return Response(
                {
                    "detail": "Cuenta creada. Asigna las áreas para enviar la invitación.",
                    "account_id": user.pk,
                    "delivery_status": "pending",
                },
                status=status.HTTP_201_CREATED,
            )
        return Response(deliver_invitation(user.pk, request.user), status=status.HTTP_201_CREATED)


class AdminResendInvitationView(APIView):
    permission_classes = [IsAdministrator]

    def post(self, request, account_id):
        if request.data:
            raise ValidationError({"detail": "El reenvío no permite modificar la cuenta."})
        return Response(deliver_invitation(account_id, request.user))


class AdminRecoveryRequestsView(APIView):
    permission_classes = [IsAdministrator]

    def get(self, request):
        serializer = ListQuerySerializer(data=request.query_params.dict())
        serializer.is_valid(raise_exception=True)
        return Response(recovery_page(request.user, serializer.validated_data))
