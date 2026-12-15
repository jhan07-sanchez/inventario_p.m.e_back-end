from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.utils.api_response import ApiResponse
from apps.users.docs.auth_docs import (
    login_schema,
    logout_schema,
    me_schema,
    refresh_schema,
)
from apps.users.serializers.auth.auth_logout_serializer import AuthLogoutSerializer
from apps.users.serializers.auth.auth_refresh_serializer import AuthRefreshSerializer
from apps.users.serializers.auth.login_serializer import (
    AuthLoginSerializer,
    LoginResponseSerializer,
)
from apps.users.serializers.auth.me_serializer import MeResponseSerializer
from apps.users.services.auth_service import AuthService


class AuthLoginView(APIView):
    """Endpoint encargado del inicio de sesión."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_login"

    @login_schema
    def post(self, request):
        """Autentica un usuario y devuelve usuario con tokens JWT."""

        serializer = AuthLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        login_result = AuthService.login(
            email=serializer.validated_data["email"],
            password=serializer.validated_data["password"],
        )

        response_serializer = LoginResponseSerializer(login_result)

        return ApiResponse.success(
            message="Inicio de sesión exitoso.",
            code="LOGIN_SUCCESS",
            data=response_serializer.data,
            status_code=status.HTTP_200_OK,
        )


class MeView(APIView):
    """Endpoint que retorna la información del usuario autenticado."""

    permission_classes = [IsAuthenticated]

    @me_schema
    def get(self, request):
        """Retorna únicamente la información del usuario autenticado."""

        me_result = AuthService.me(request.user)
        serializer = MeResponseSerializer(me_result)

        return ApiResponse.success(
            message="Información del usuario obtenida correctamente.",
            code="USER_ME_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )


class AuthRefreshView(APIView):
    """Endpoint para renovar el Access Token."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_refresh"

    @refresh_schema
    def post(self, request):
        serializer = AuthRefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = AuthService.refresh_token(serializer.validated_data)

        return ApiResponse.success(
            message="Token renovado correctamente.",
            code="TOKEN_REFRESHED",
            data=data,
            status_code=status.HTTP_200_OK,
        )


class AuthLogoutView(APIView):
    """Endpoint encargado del cierre de sesión."""

    permission_classes = [IsAuthenticated]

    @logout_schema
    def post(self, request):
        """Invalida el Refresh Token para cerrar la sesión."""

        serializer = AuthLogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        AuthService.logout(
            refresh_token=serializer.validated_data["refresh"],
            user=request.user,
        )

        return ApiResponse.success(
            message="Cierre de sesión exitoso.",
            code="LOGOUT_SUCCESS",
            status_code=status.HTTP_200_OK,
        )


class _AuthActivateAccountSerializer(serializers.Serializer):
    uidb64 = serializers.CharField(required=True, allow_blank=False)
    token = serializers.CharField(required=True, allow_blank=False)
    new_password = serializers.CharField(
        required=True, write_only=True, min_length=8, trim_whitespace=False
    )


class AuthActivateAccountView(APIView):
    """Endpoint público de un solo uso para activar una cuenta empresarial con token."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_login"
    serializer_class = _AuthActivateAccountSerializer

    @extend_schema(
        tags=["Autenticación"],
        summary="Activar cuenta empresarial con token",
        request=_AuthActivateAccountSerializer,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        serializer = _AuthActivateAccountSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = AuthService.activate_account(
            uidb64=serializer.validated_data["uidb64"],
            token=serializer.validated_data["token"],
            new_password=serializer.validated_data["new_password"],
        )

        return ApiResponse.success(
            message="Cuenta activada y contraseña definida correctamente. Ya puedes iniciar sesión.",
            code="ACCOUNT_ACTIVATED",
            data={"username": user.username, "email": user.email},
            status_code=status.HTTP_200_OK,
        )
