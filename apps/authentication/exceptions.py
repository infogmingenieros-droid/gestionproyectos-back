from rest_framework import status
from rest_framework.exceptions import APIException

from apps.exceptions import DEFAULT_TITLES


class AuthAPIException(APIException):
    title = None

    def __init__(self, detail=None, code=None, title=None):
        super().__init__(detail=detail, code=code)
        self.title = title or self.title or DEFAULT_TITLES.get(self.status_code, "Error de autenticación")


class InvalidCredentialsError(AuthAPIException):
    status_code = status.HTTP_401_UNAUTHORIZED
    title = "Credenciales no válidas"
    default_detail = "El correo o la contraseña no son correctos."
    default_code = "invalid_credentials"


class InvalidTokenCredentialsError(AuthAPIException):
    status_code = status.HTTP_401_UNAUTHORIZED
    title = "Credenciales no válidas"
    default_detail = "Credenciales no válidas."
    default_code = "invalid_token"


class AccountNotAuthorizedError(AuthAPIException):
    status_code = status.HTTP_401_UNAUTHORIZED
    title = "Cuenta no autorizada"
    default_detail = "Tu cuenta no está autorizada para iniciar sesión."
    default_code = "account_not_authorized"


class InvalidAuthLinkError(AuthAPIException):
    status_code = status.HTTP_400_BAD_REQUEST
    title = "Enlace no válido"
    default_detail = "El enlace no es válido o ya venció."
    default_code = "invalid_link"
