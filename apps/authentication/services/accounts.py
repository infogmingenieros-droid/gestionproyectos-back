from collections.abc import Mapping
from datetime import timedelta
import hmac
import time
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

from apps.organization.models import Area
from apps.workers.models import ROLES, Worker, WorkerArea
from apps.workers.services.areas import area_summary, authorized_areas

from ..audit import record_auth_event
from ..mail import DeliveryError, send_link
from ..models import AuthToken, Invitation, RecoveryRequest
from ..security import consume_send_quota
from ..serializers import PasswordSerializer
from ..tokens import InvalidToken, consume_stored, decode_token, digest_token, inspect_stored, issue_stored
from .eligibility import account_eligible


class InvitationConflict(APIException):
    status_code = 409
    default_detail = "Hay un envío en curso. Espera unos segundos y vuelve a intentarlo."
    default_code = "conflict"


class InvitationDeliveryError(APIException):
    status_code = 503
    default_detail = "No se pudo confirmar la entrega del correo de invitación."
    default_code = "service_unavailable"

    def __init__(self, detail=None, code=None):
        super().__init__(detail=detail, code=code)
        self.title = "Cuenta creada, correo pendiente"


class RecoveryDeliveryError(APIException):
    status_code = 503
    default_detail = "No se pudo enviar el correo de recuperación. Intenta nuevamente más tarde."
    default_code = "service_unavailable"

    def __init__(self, detail=None, code=None):
        super().__init__(detail=detail, code=code)
        self.title = "No se pudo enviar el correo"


INVITATION_FAILED_DETAIL = (
    "La cuenta quedó pendiente: el proveedor de correo rechazó el envío. "
    "Reenvía desde Cuentas y accesos; si persiste, revisa el remitente configurado."
)
INVITATION_UNCONFIRMED_DETAIL = (
    "La cuenta quedó pendiente: no se confirmó el envío del correo. "
    "Espera un momento y reenvía desde Cuentas y accesos."
)
RESET_LINK_DETAIL = "Se envió el enlace de recuperación a tu correo."


def email_digest(email):
    return digest_token(email.strip().lower())


def deliver_activation(email, name, token):
    for attempt in range(2):
        try:
            return send_link(email, name, "activation", token)
        except DeliveryError:
            if attempt == 1:
                raise
            time.sleep(1)


def register_account(data, actor):
    try:
        with transaction.atomic():
            if data["role"] not in ROLES:
                raise ValidationError({"role": "El rol no está disponible"})
            area_ids = [] if data["role"] == "ADMINISTRADOR" else list(data["area_ids"])
            selected = list(Area.objects.select_for_update().filter(active=True, pk__in=area_ids))
            if len(selected) != len(area_ids):
                raise ValidationError({"area_ids": "Hay áreas inexistentes o inactivas."})

            user = Worker.objects.create(
                first_names=data["first_names"],
                last_names=data["last_names"],
                email=data["email"],
                password=make_password(None),
                rol=data["role"],
                active=False,
            )
            if area_ids:
                WorkerArea.objects.bulk_create([WorkerArea(worker=user, area_id=area_id) for area_id in area_ids])
            Invitation.objects.create(user=user, created_by=actor, email_digest=email_digest(user.email))
    except IntegrityError:
        if Worker.objects.filter(email__iexact=data["email"]).exists():
            raise ValidationError({"email": "El correo ya está registrado"}) from None
        raise
    return user


def deliver_invitation(user_id, actor):
    with transaction.atomic():
        user = Worker.objects.select_for_update().filter(pk=user_id).first()
        if user is None or user.active or user.has_usable_password() or not user.email or not user.global_role:
            raise ValidationError({"detail": "La cuenta pendiente no está disponible."})
        if user.global_role != "ADMINISTRADOR" and not WorkerArea.objects.filter(worker=user, area__active=True).exists():
            raise ValidationError({"detail": "La cuenta no tiene áreas activas disponibles."})
        invitation, _ = Invitation.objects.get_or_create(
            user=user, defaults={"created_by": actor, "email_digest": email_digest(user.email)}
        )
        now = timezone.now()
        if (
            invitation.delivery_status == "sending"
            and invitation.last_attempt_at
            and invitation.last_attempt_at > now - timedelta(seconds=60)
        ):
            raise InvitationConflict
        consume_send_quota("activation", user.pk)
        token = issue_stored(user, "activation", now + timedelta(hours=settings.AUTH_LINK_HOURS), revoke_previous=True)
        record = AuthToken.objects.get(digest=digest_token(token))
        invitation.token = record
        invitation.email_digest = email_digest(user.email)
        invitation.delivery_status = "sending"
        invitation.last_attempt_at = now
        invitation.provider_message_id = ""
        invitation.save()
    try:
        message_id = deliver_activation(user.email, user.first_names, token)
    except DeliveryError as error:
        Invitation.objects.filter(pk=invitation.pk, token=record).update(delivery_status=error.delivery_status)
        if error.delivery_status == "failed":
            AuthToken.objects.filter(pk=record.pk).update(consumed_at=timezone.now())
        record_auth_event(
            "invitation_failed",
            actor_id=getattr(actor, "pk", None),
            account_id=user.pk,
            detail=error.delivery_status,
        )
        detail = (
            INVITATION_FAILED_DETAIL
            if error.delivery_status == "failed"
            else INVITATION_UNCONFIRMED_DETAIL
        )
        raise InvitationDeliveryError(
            {
                "detail": detail,
                "account_id": user.pk,
                "delivery_status": error.delivery_status,
            }
        ) from None
    Invitation.objects.filter(pk=invitation.pk, token=record).update(
        delivery_status="accepted", provider_message_id=message_id
    )
    record_auth_event(
        "invitation_sent",
        actor_id=getattr(actor, "pk", None),
        account_id=user.pk,
    )
    return {
        "detail": "Correo de activación enviado. Puede tardar unos minutos; revisa también la carpeta de spam.",
        "account_id": user.pk,
        "delivery_status": "accepted",
    }


def request_password_reset(email):
    consume_send_quota("recovery", email)
    with transaction.atomic():
        user = (
            Worker.objects.select_for_update()
            .filter(email__iexact=email)
            .first()
        )
        if not user:
            raise ValidationError({"detail": "No existe una cuenta registrada con ese correo."})
        if not user.active:
            raise ValidationError(
                {"detail": "La cuenta aún no está activa. Actívala desde tu invitación o contacta al administrador."}
            )
        if not account_eligible(user):
            raise ValidationError(
                {"detail": "La cuenta no está habilitada para restablecer la contraseña. Contacta al administrador."}
            )
        expires_at = timezone.now() + timedelta(hours=settings.AUTH_LINK_HOURS)
        token = issue_stored(user, "reset", expires_at, revoke_previous=True)
        record = AuthToken.objects.get(digest=digest_token(token))
    try:
        send_link(user.email, user.first_names, "reset", token)
    except DeliveryError:
        AuthToken.objects.filter(pk=record.pk).update(consumed_at=timezone.now())
        record_auth_event("recovery_reset_failed", account_id=user.pk)
        raise RecoveryDeliveryError from None
    RecoveryRequest.objects.create(user=user)
    record_auth_event("recovery_reset_issued", account_id=user.pk)
    return {"detail": RESET_LINK_DETAIL}


def link_account(token, purpose):
    record = inspect_stored(token, purpose)
    user = record.user
    if not user.email or not user.global_role:
        raise InvalidToken
    if purpose == "activation":
        invitation = Invitation.objects.filter(user=user, token=record).first()
        if (
            user.active
            or invitation is None
            or not hmac.compare_digest(invitation.email_digest, email_digest(user.email))
        ):
            raise InvalidToken
        if user.global_role != "ADMINISTRADOR" and not WorkerArea.objects.filter(worker=user, area__active=True).exists():
            raise InvalidToken
    elif not account_eligible(user):
        raise InvalidToken
    return user


def link_details(token, purpose):
    user = link_account(token, purpose)
    return {
        "first_names": user.first_names,
        "last_names": user.last_names,
        "email": user.email,
        "role": user.global_role,
        **area_summary(user),
    }


def validate_link_password(data, purpose):
    if not isinstance(data, Mapping):
        raise ValidationError({"detail": "Se requiere un objeto de datos."})
    user = link_account(data.get("token", ""), purpose)
    serializer = PasswordSerializer(data=data, context={"user": user})
    serializer.is_valid(raise_exception=True)
    return user, serializer.validated_data


def complete_password(data, purpose):
    if not isinstance(data, Mapping):
        raise ValidationError({"detail": "Se requiere un objeto de datos."})
    claims = decode_token(data.get("token", ""), purpose)
    with transaction.atomic():
        Worker.objects.select_for_update().get(pk=int(claims["sub"]))
        user, validated = validate_link_password(data, purpose)
        consume_stored(validated["token"], purpose)
        user.set_password(validated["password"])
        fields = ["password"]
        if purpose == "activation":
            user.active = True
            fields.append("active")
        user.save(update_fields=fields)
        if purpose == "reset":
            RecoveryRequest.objects.filter(user=user, resolved_at__isnull=True).update(resolved_at=timezone.now())
            record_auth_event("recovery_reset_completed", account_id=user.pk)
        AuthToken.objects.filter(user=user, consumed_at__isnull=True).update(consumed_at=timezone.now())
