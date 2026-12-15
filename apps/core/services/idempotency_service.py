import hashlib
import json
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Optional

from django.core.files.uploadedfile import UploadedFile
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from apps.core.models.idempotency_key import IdempotencyKey

logger = logging.getLogger(__name__)


class IdempotencyService:
    """
    Motor transaccional de idempotencia HTTP respaldado en base de datos.

    Garantiza que reintentos concurrentes o secuenciales con el mismo encabezado
    `Idempotency-Key` devuelvan exactamente la respuesta original sin duplicar
    operaciones financieras ni movimientos de inventario.
    """

    MAX_KEY_LENGTH = 128

    @classmethod
    def extract_key(cls, request) -> Optional[str]:
        headers = getattr(request, "headers", None) or {}
        meta = getattr(request, "META", None) or {}
        raw = (
            headers.get("Idempotency-Key")
            or headers.get("idempotency-key")
            or headers.get("X-Idempotency-Key")
            or headers.get("x-idempotency-key")
            or meta.get("HTTP_IDEMPOTENCY_KEY")
            or meta.get("HTTP_X_IDEMPOTENCY_KEY")
        )
        if raw is None:
            return None
        return str(raw)

    @classmethod
    def _normalize_for_hash(cls, value):
        if isinstance(value, UploadedFile):
            return {
                "__file__": getattr(value, "name", ""),
                "size": getattr(value, "size", 0),
                "content_type": getattr(value, "content_type", ""),
            }
        if isinstance(value, dict):
            return {str(k): cls._normalize_for_hash(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [cls._normalize_for_hash(item) for item in value]
        return value

    @classmethod
    def build_request_hash(
        cls,
        *,
        request,
        company_scope: str,
    ) -> str:
        raw_body = getattr(request, "data", None)
        meta = getattr(request, "META", None) or {}
        payload = {
            "method": getattr(request, "method", "POST"),
            "path": getattr(request, "path", ""),
            "query": meta.get("QUERY_STRING", ""),
            "company_scope": company_scope,
            "body": cls._normalize_for_hash(raw_body),
        }
        canonical = json.dumps(
            payload, sort_keys=True, cls=DjangoJSONEncoder, default=str
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def _serialize_body(cls, data) -> dict | list | None:
        if data is None:
            return None
        return json.loads(json.dumps(data, cls=DjangoJSONEncoder))

    @classmethod
    def execute(
        cls,
        *,
        request,
        scope: str,
        company_id: Optional[int],
        handler: Callable[[], Response],
        required: bool = False,
    ) -> Response:
        raw_key = cls.extract_key(request)
        if raw_key is None:
            if required:
                return Response(
                    {
                        "success": False,
                        "code": "IDEMPOTENCY_KEY_REQUIRED",
                        "message": (
                            "Esta operación requiere el encabezado "
                            "Idempotency-Key para evitar registros duplicados."
                        ),
                        "data": None,
                        "errors": None,
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return handler()

        key = raw_key.strip()
        if not key or len(key) > cls.MAX_KEY_LENGTH:
            return Response(
                {
                    "success": False,
                    "code": "INVALID_IDEMPOTENCY_KEY",
                    "message": (
                        f"El encabezado Idempotency-Key debe tener entre 1 y {cls.MAX_KEY_LENGTH} caracteres."
                    ),
                    "data": None,
                    "errors": None,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return handler()

        company_scope = str(company_id) if company_id is not None else "global"
        request_hash = cls.build_request_hash(
            request=request,
            company_scope=company_scope,
        )
        now = timezone.now()

        try:
            with transaction.atomic():
                existing = (
                    IdempotencyKey.objects.select_for_update()
                    .filter(
                        company_scope=company_scope,
                        user=user,
                        scope=scope,
                        idempotency_key=key,
                    )
                    .first()
                )
                if existing and existing.expires_at <= now:
                    existing.delete()
                    existing = None

                if existing is not None:
                    if existing.request_hash != request_hash:
                        return Response(
                            {
                                "success": False,
                                "code": "IDEMPOTENCY_CONFLICT",
                                "message": (
                                    "La clave Idempotency-Key ya fue usada con una carga de petición diferente."
                                ),
                                "data": None,
                                "errors": None,
                            },
                            status=status.HTTP_409_CONFLICT,
                        )
                    if existing.status == IdempotencyKey.Status.COMPLETED:
                        replayed = Response(
                            existing.response_body,
                            status=existing.response_status or status.HTTP_200_OK,
                        )
                        replayed["X-Idempotency-Key"] = key
                        replayed["X-Idempotency-Replayed"] = "true"
                        return replayed
                    if existing.status == IdempotencyKey.Status.IN_PROGRESS:
                        return Response(
                            {
                                "success": False,
                                "code": "IDEMPOTENCY_IN_PROGRESS",
                                "message": (
                                    "Ya existe una solicitud en curso con esta clave de idempotencia."
                                ),
                                "data": None,
                                "errors": None,
                            },
                            status=status.HTTP_409_CONFLICT,
                        )
                    existing.status = IdempotencyKey.Status.IN_PROGRESS
                    existing.request_method = getattr(request, "method", "POST")[:10]
                    existing.request_path = getattr(request, "path", "")[:255]
                    existing.expires_at = now + timedelta(hours=24)
                    existing.save(
                        update_fields=[
                            "status",
                            "request_method",
                            "request_path",
                            "expires_at",
                            "updated_at",
                        ]
                    )
                    record_pk = existing.pk
                else:
                    record = IdempotencyKey.objects.create(
                        company_id=company_id,
                        company_scope=company_scope,
                        user=user,
                        scope=scope,
                        idempotency_key=key,
                        request_method=getattr(request, "method", "POST")[:10],
                        request_path=getattr(request, "path", "")[:255],
                        request_hash=request_hash,
                        status=IdempotencyKey.Status.IN_PROGRESS,
                        expires_at=now + timedelta(hours=24),
                    )
                    record_pk = record.pk
        except IntegrityError:
            committed = IdempotencyKey.objects.filter(
                company_scope=company_scope,
                user=user,
                scope=scope,
                idempotency_key=key,
            ).first()
            if committed and committed.status == IdempotencyKey.Status.COMPLETED:
                if committed.request_hash != request_hash:
                    return Response(
                        {
                            "success": False,
                            "code": "IDEMPOTENCY_CONFLICT",
                            "message": (
                                "La clave Idempotency-Key ya fue usada con una carga de petición diferente."
                            ),
                            "data": None,
                            "errors": None,
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                replayed = Response(
                    committed.response_body,
                    status=committed.response_status or status.HTTP_200_OK,
                )
                replayed["X-Idempotency-Key"] = key
                replayed["X-Idempotency-Replayed"] = "true"
                return replayed
            return Response(
                {
                    "success": False,
                    "code": "IDEMPOTENCY_IN_PROGRESS",
                    "message": (
                        "Solicitud concurrente duplicada detectada para la clave de idempotencia."
                    ),
                    "data": None,
                    "errors": None,
                },
                status=status.HTTP_409_CONFLICT,
            )

        prev_active = getattr(request, "_idempotency_active", False)
        request._idempotency_active = True
        try:
            response = handler()
        except Exception:
            try:
                IdempotencyKey.objects.filter(
                    pk=record_pk,
                    status=IdempotencyKey.Status.IN_PROGRESS,
                ).delete()
            except DatabaseError:
                logger.warning(
                    "No se pudo limpiar la clave de idempotencia #%s tras excepción.",
                    record_pk,
                    exc_info=True,
                )
            raise
        finally:
            request._idempotency_active = prev_active

        status_code = getattr(response, "status_code", 500)
        if 200 <= status_code < 300:
            try:
                body = cls._serialize_body(getattr(response, "data", None))
                IdempotencyKey.objects.filter(pk=record_pk).update(
                    status=IdempotencyKey.Status.COMPLETED,
                    response_status=status_code,
                    response_body=body,
                    updated_at=timezone.now(),
                )
                response["X-Idempotency-Key"] = key
            except DatabaseError:
                logger.warning(
                    "No se pudo persistir la respuesta cacheada de idempotencia #%s.",
                    record_pk,
                    exc_info=True,
                )
        else:
            try:
                IdempotencyKey.objects.filter(
                    pk=record_pk,
                    status=IdempotencyKey.Status.IN_PROGRESS,
                ).delete()
            except DatabaseError:
                logger.warning(
                    "No se pudo liberar la clave de idempotencia #%s tras error HTTP %s.",
                    record_pk,
                    status_code,
                    exc_info=True,
                )

        return response
