import re
from typing import Tuple

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.core.models.company_sequence import CompanySequence


class CompanySequenceService:
    """
    Servicio encargado de la asignación transaccional y concurrente de consecutivos
    empresariales independientes (para Ventas, Facturas, Compras, etc.).

    Utiliza bloqueos pesimistas a nivel de fila (SELECT FOR UPDATE) dentro de una
    transacción atómica para evitar colisiones de numeración (Race Conditions)
    garantizando unicidad por empresa.
    """

    @classmethod
    @transaction.atomic
    def get_next_number(
        cls,
        company_id: int,
        document_type: str = CompanySequence.DocumentType.SALE,
        prefix: str = "VTA",
        padding: int = 6,
    ) -> Tuple[int, str]:
        """
        Obtiene e incrementa atómicamente el siguiente consecutivo para la empresa y tipo de documento.

        Retorna:
            tuple: (int: siguiente número entero, str: código formateado ej. 'VTA-000001')
        """
        if not company_id:
            raise ValidationError(
                "No se puede generar un consecutivo sin una empresa activa (company_id no válido)."
            )

        clean_prefix = (prefix or "DOC").strip().upper().rstrip("-")[:10] or "DOC"

        # 1. Bloqueo de fila exclusivo para la empresa y tipo de documento
        sequence = (
            CompanySequence.objects.select_for_update()
            .filter(company_id=company_id, document_type=document_type)
            .first()
        )

        if not sequence:
            # Inicializar contador respetando consecutivos históricos existentes.
            # Savepoint para manejar carrera si dos hilos intentan crear la secuencia simultáneamente en PostgreSQL.
            initial_count = cls._calculate_initial_seed(
                company_id, document_type, clean_prefix
            )
            try:
                with transaction.atomic():
                    sequence, _ = (
                        CompanySequence.objects.select_for_update().get_or_create(
                            company_id=company_id,
                            document_type=document_type,
                            defaults={
                                "prefix": clean_prefix,
                                "current_number": initial_count,
                                "padding": padding,
                            },
                        )
                    )
            except IntegrityError:
                sequence = CompanySequence.objects.select_for_update().get(
                    company_id=company_id, document_type=document_type
                )

        # 2. Actualizar prefijo si cambió la configuración (solo aplica a emisiones futuras)
        update_fields = ["current_number", "updated_at"]
        if sequence.prefix != clean_prefix:
            sequence.prefix = clean_prefix
            update_fields.append("prefix")

        # 3. Incrementar número de forma atómica
        sequence.current_number += 1
        sequence.save(update_fields=update_fields)

        formatted_number = (
            f"{sequence.prefix}-{sequence.current_number:0{sequence.padding}d}"
        )
        return sequence.current_number, formatted_number

    @classmethod
    def _calculate_initial_seed(
        cls,
        company_id: int,
        document_type: str,
        prefix: str,
    ) -> int:
        """
        Determina el número base inicial inspeccionando registros existentes
        para no colisionar con numeraciones históricas previas.
        """
        existing_numbers: list[str] = []

        if document_type == CompanySequence.DocumentType.SALE:
            from apps.sales.models.sale import Sale

            manager = getattr(Sale, "all_objects", Sale.objects)
            existing_numbers = list(
                manager.filter(company_id=company_id).values_list(
                    "sale_number", flat=True
                )
            )
            pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
        elif document_type in (
            CompanySequence.DocumentType.INVOICE,
            CompanySequence.DocumentType.POS_TICKET,
        ):
            from apps.invoices.models import Invoice

            inv_doc_type = (
                Invoice.DocumentType.SALE_INVOICE
                if document_type == CompanySequence.DocumentType.INVOICE
                else Invoice.DocumentType.POS_TICKET
            )
            manager = getattr(Invoice, "all_objects", Invoice.objects)
            existing_numbers = list(
                manager.filter(
                    company_id=company_id,
                    document_type=inv_doc_type,
                ).values_list("invoice_number", flat=True)
            )
            # Considerar tanto el formato nuevo PREFIX-000001 como históricos (FAC-VTA-..., TCK-VTA-...)
            pattern = re.compile(
                rf"^(?:{re.escape(prefix)}|FAC-VTA|TCK-VTA|TCK)-(\d+)$"
            )
        else:
            return 0

        max_num = 0
        for s_num in existing_numbers:
            if not s_num:
                continue
            match = pattern.match(str(s_num).strip())
            if match:
                try:
                    val = int(match.group(1))
                    if val > max_num:
                        max_num = val
                except (ValueError, TypeError):
                    pass

        return max_num
