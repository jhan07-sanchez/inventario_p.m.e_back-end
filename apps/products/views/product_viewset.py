from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter, SearchFilter

from apps.core.security import HasPermission
from apps.core.views.base_viewset import BaseViewSet
from apps.products.docs.product_docs import (
    product_create_schema,
    product_delete_schema,
    product_detail_schema,
    product_list_schema,
    product_partial_update_schema,
    product_restore_schema,
    product_search_schema,
    product_update_schema,
)
from apps.products.models import Product
from apps.products.selectors.product_selector import ProductSelector
from apps.products.serializers.product_serializer import (
    ProductCreateSerializer,
    ProductDetailSerializer,
    ProductListSerializer,
    ProductSearchSerializer,
    ProductUpdateSerializer,
)
from apps.products.services.product_service import ProductService
from apps.users.permissions import IsAuthenticatedAndActive


class ProductViewSet(BaseViewSet):
    """
    ViewSet encargado de administrar los productos
    del sistema.
    """

    queryset = Product.objects.none()

    permission_classes = [IsAuthenticatedAndActive]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["code", "barcode", "name", "description"]

    def get_permissions(self):
        """
        Retorna los permisos requeridos según la acción.
        """

        permission_map = {
            "list": (
                IsAuthenticatedAndActive,
                HasPermission("products.view"),
            ),
            "retrieve": (
                IsAuthenticatedAndActive,
                HasPermission("products.view"),
            ),
            "create": (
                IsAuthenticatedAndActive,
                HasPermission("products.create"),
            ),
            "update": (
                IsAuthenticatedAndActive,
                HasPermission("products.update"),
            ),
            "partial_update": (
                IsAuthenticatedAndActive,
                HasPermission("products.update"),
            ),
            "destroy": (
                IsAuthenticatedAndActive,
                HasPermission("products.delete"),
            ),
            "restore": (
                IsAuthenticatedAndActive,
                HasPermission("products.update"),
            ),
            "search": (IsAuthenticatedAndActive, HasPermission("products.view")),
        }

        classes = permission_map.get(
            self.action,
            (
                IsAuthenticatedAndActive,
                HasPermission("products.view"),
            ),
        )

        return [permission() for permission in classes]

    def get_queryset(self):
        """
        Retorna el queryset de productos confinado al tenant activo.
        """
        company_id = self.get_company_id(self.request)
        qs = ProductSelector.get_products(company_id=company_id)
        return self.isolate_queryset(qs)

    def get_serializer_class(self):
        """
        Retorna el serializer correspondiente según
        la acción ejecutada.
        """

        if self.action == "list":
            return ProductListSerializer

        if self.action == "retrieve":
            return ProductDetailSerializer

        if self.action == "create":
            return ProductCreateSerializer

        if self.action in (
            "update",
            "partial_update",
        ):
            return ProductUpdateSerializer

        return ProductDetailSerializer

    @product_list_schema
    def list(self, request, *args, **kwargs):
        """
        Lista todos los productos.
        """

        queryset = self.filter_queryset(
            self.get_queryset(),
        )

        page = self.paginate_queryset(
            queryset,
        )

        if page is not None:
            serializer = self.get_serializer(
                page,
                many=True,
            )

            return self.get_paginated_response(
                serializer.data,
            )

        serializer = self.get_serializer(
            queryset,
            many=True,
        )

        return self.success_response(
            message="Productos obtenidos correctamente.",
            code="PRODUCTS_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @product_detail_schema
    def retrieve(self, request, *args, **kwargs):
        """
        Obtiene el detalle de un producto garantizando aislamiento tenant.
        """

        product = self.get_object()

        serializer = self.get_serializer(
            product,
        )

        return self.success_response(
            message="Producto obtenido correctamente.",
            code="PRODUCT_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @product_create_schema
    def create(self, request, *args, **kwargs):
        """
        Crea un nuevo producto.
        """

        serializer = self.get_serializer(
            data=request.data,
        )

        serializer.is_valid(
            raise_exception=True,
        )

        try:
            validated_data = dict(serializer.validated_data)
            company_id = self.get_company_id(request)
            if (
                company_id
                and "company" not in validated_data
                and "company_id" not in validated_data
            ):
                validated_data["company_id"] = company_id
            elif (
                not company_id
                and "company" not in validated_data
                and "company_id" not in validated_data
                and not getattr(request.user, "is_superuser", False)
            ):
                return self.error_response(
                    message="Se requiere una empresa activa para crear productos.",
                    code="COMPANY_REQUIRED",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

            product = ProductService.create_product(
                validated_data,
            )

            response_serializer = ProductDetailSerializer(
                product,
            )

            return self.success_response(
                message="Producto creado correctamente.",
                code="PRODUCT_CREATED",
                data=response_serializer.data,
                status_code=status.HTTP_201_CREATED,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible crear el producto.",
            )

    @product_update_schema
    def update(self, request, *args, **kwargs):
        """
        Actualiza completamente un producto garantizando aislamiento tenant.
        """

        product = self.get_object()

        serializer = self.get_serializer(
            product,
            data=request.data,
        )

        serializer.is_valid(
            raise_exception=True,
        )

        try:
            product = ProductService.update_product(
                product,
                serializer.validated_data,
            )

            response_serializer = ProductDetailSerializer(
                product,
            )

            return self.success_response(
                message="Producto actualizado correctamente.",
                code="PRODUCT_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar el producto.",
            )

    @product_partial_update_schema
    def partial_update(self, request, *args, **kwargs):
        """
        Actualiza parcialmente un producto garantizando aislamiento tenant.
        """

        product = self.get_object()

        serializer = self.get_serializer(
            product,
            data=request.data,
            partial=True,
        )

        serializer.is_valid(
            raise_exception=True,
        )

        try:
            product = ProductService.update_product(
                product,
                serializer.validated_data,
            )

            response_serializer = ProductDetailSerializer(
                product,
            )

            return self.success_response(
                message="Producto actualizado correctamente.",
                code="PRODUCT_PARTIAL_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar el producto.",
            )

    @product_delete_schema
    def destroy(self, request, *args, **kwargs):
        """
        Realiza la desactivación lógica de un producto garantizando aislamiento tenant.
        """

        product = self.get_object()

        try:
            ProductService.deactivate_product(
                product,
            )

            return self.success_response(
                message="Producto desactivado correctamente.",
                code="PRODUCT_DELETED",
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible desactivar el producto.",
            )

    @product_restore_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="restore",
    )
    def restore(
        self,
        request,
        pk=None,
    ):
        """
        Restaura un producto previamente desactivado.
        """

        qs = self.isolate_queryset(
            ProductSelector().get_queryset(include_deleted=True)
        )
        product = get_object_or_404(qs, id_product=pk)

        try:
            ProductService.restore_product(
                product,
            )

            serializer = ProductDetailSerializer(
                product,
            )

            return self.success_response(
                message="Producto restaurado correctamente.",
                code="PRODUCT_RESTORED",
                data=serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible restaurar el producto.",
            )

    @product_search_schema
    @action(
        detail=False,
        methods=["get"],
        url_path="search",
        url_name="search",
    )
    def search(self, request, *args, **kwargs):
        """
        Busqueda de productos para autocompletado (POS).
        Query params:
            q (str): Término de búsqueda (código, nombre o barcode).
            limit (int): Máximo de resultados. Default 20, tope 50.

        Retorna una lista plana de productos activos de la empresa.
        """

        query = request.query_params.get("q", "").strip()

        try:
            limit = int(request.query_params.get("limit", 20))
        except (TypeError, ValueError):
            limit = 20

        limit = max(1, min(limit, 50))
        company_id = self.get_company_id(request)
        if company_id is None and not getattr(request.user, "is_superuser", False):
            return self.success_response(
                message="Productos obtenidos correctamente.",
                code="PRODUCTS_SEARCHED",
                data=[],
                status_code=status.HTTP_200_OK,
            )

        products = ProductSelector.search_products(
            query=query,
            limit=limit,
            company_id=company_id,
        )

        serializer = ProductSearchSerializer(
            products,
            many=True,
        )

        return self.success_response(
            message="Productos obtenidos correctamente.",
            code="PRODUCTS_SEARCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )
