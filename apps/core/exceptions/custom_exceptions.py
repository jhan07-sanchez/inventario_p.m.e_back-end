from rest_framework.exceptions import APIException

from apps.core.exceptions.error_codes import ErrorCodes


class BusinessException(APIException):
    """
    Excepción base para reglas de negocio.
    """

    status_code = 400

    default_detail = "Ha ocurrido un error."

    default_code = ErrorCodes.VALIDATION_ERROR


class UserAlreadyExistsException(BusinessException):
    default_detail = "El usuario ya existe."

    default_code = ErrorCodes.USER_ALREADY_EXISTS


class EmailAlreadyExistsException(BusinessException):
    default_detail = "El correo electrónico ya existe."
    default_code = ErrorCodes.EMAIL_ALREADY_EXISTS


class DocumentAlreadyExistsException(BusinessException):
    default_detail = "El número de documento ya existe."
    default_code = ErrorCodes.DOCUMENT_ALREADY_EXISTS


class RoleAlreadyExistsException(BusinessException):
    default_detail = "El rol ya existe."
    default_code = ErrorCodes.ROLE_ALREADY_EXISTS


class UserInactiveException(BusinessException):
    default_detail = "El usuario se encuentra inactivo."
    default_code = ErrorCodes.USER_INACTIVE


class RoleInactiveException(BusinessException):
    default_detail = "El rol se encuentra inactivo."
    default_code = ErrorCodes.ROLE_INACTIVE


class NoActiveRoleException(BusinessException):
    """Se lanza cuando el usuario no tiene ningún rol activo."""

    default_detail = "El usuario no tiene ningún rol activo asignado."
    default_code = ErrorCodes.NO_ACTIVE_ROLE
    status_code = 403


class NoPermissionsException(BusinessException):
    """Se lanza cuando el usuario no posee permisos efectivos."""

    default_detail = "El usuario no posee permisos en el sistema."
    default_code = ErrorCodes.NO_PERMISSIONS
    status_code = 403


class UserRoleAlreadyExistsException(BusinessException):
    """
    Se lanza cuando un usuario ya tiene asignado
    el mismo rol.
    """

    default_detail = "El usuario ya tiene asignado este rol."
    default_code = ErrorCodes.USER_ROLE_ALREADY_EXISTS


class InvalidCredentialsException(BusinessException):
    default_detail = "Nombre de usuario o contraseña incorrectos."
    default_code = ErrorCodes.AUTHENTICATION_FAILED
    status_code = 401


class InvalidTokenException(BusinessException):
    default_detail = "El token es inválido o ha expirado."
    default_code = ErrorCodes.AUTHENTICATION_FAILED
    status_code = 401


class InvalidRolePermissionsException(BusinessException):
    """
    Se lanza cuando un rol contiene permisos
    que no están registrados en SecurityRegistry.
    """

    default_detail = (
        "El rol contiene permisos no registrados en el catálogo de seguridad."
    )
    default_code = ErrorCodes.INVALID_ROLE_PERMISSIONS


class CustomerAlreadyExistsException(BusinessException):
    default_detail = "El cliente ya existe."
    default_code = ErrorCodes.CUSTOMER_ALREADY_EXISTS


class CustomerInactiveException(BusinessException):
    default_detail = "El cliente se encuentra inactivo."
    default_code = ErrorCodes.CUSTOMER_INACTIVE


class SupplierAlreadyExistsException(BusinessException):
    """
    Se lanza cuando ya existe un proveedor
    con el mismo numero de documento.
    """

    default_detail = "El proveedor ya existe."
    default_code = ErrorCodes.SUPPLIER_ALREADY_EXISTS


class SupplierInactiveException(BusinessException):
    """
    Se lanza cuando el proveedor se encuentra inactivo.
    """

    default_detail = "El proveedor se encuentra inactivo."
    default_code = ErrorCodes.SUPPLIER_INACTIVE


class CategoryAlreadyExistsException(BusinessException):
    """
    Se lanza cuando ya existe una categoria
    """

    default_detail = "La categoria ya existe."
    default_code = ErrorCodes.CATEGORY_ALREADY_EXISTS


class CategoryInactiveException(BusinessException):
    """
    Se lanza cuando una categoria se encuentra inactiva
    """

    default_detail = "La categoria de encuentra Inactiva."
    default_code = ErrorCodes.CATEGORY_INACTIVE


class ProductAlreadyExistsException(BusinessException):
    """
    Se lanza cuando ya existe un producto
    con el mismo código interno o código de barras.
    """

    default_detail = "El producto ya existe."
    default_code = ErrorCodes.PRODUCT_ALREADY_EXISTS


class ProductInactiveException(BusinessException):
    """
    Se lanza cuando un producto se encuentra inactivo.
    """

    default_detail = "El producto se encuentra inactivo."
    default_code = ErrorCodes.PRODUCT_INACTIVE


class ProductCodeAlreadyExistsException(BusinessException):
    """
    Se lanza cuando ya existe un producto
    con el mismo código interno.
    """

    default_detail = "El código interno del producto ya existe."
    default_code = ErrorCodes.PRODUCT_CODE_ALREADY_EXISTS


class ProductBarcodeAlreadyExistsException(BusinessException):
    """
    Se lanza cuando ya existe un producto
    con el mismo código de barras.
    """

    default_detail = "El código de barras del producto ya existe."
    default_code = ErrorCodes.PRODUCT_BARCODE_ALREADY_EXISTS


class PurchaseNotFoundException(BusinessException):
    default_detail = "La compra especificada no existe."
    default_code = ErrorCodes.PURCHASE_NOT_FOUND
    status_code = 404


class InvalidPurchaseStateException(BusinessException):
    default_detail = "El estado actual de la compra no permite realizar esta operación."
    default_code = ErrorCodes.INVALID_PURCHASE_STATE


class InvalidPurchaseTransitionException(BusinessException):
    default_detail = "La transición de estado solicitada no es válida para esta compra."
    default_code = ErrorCodes.INVALID_PURCHASE_TRANSITION


class PurchaseHasNoDetailsException(BusinessException):
    default_detail = "La compra no tiene detalles asociados. No puede ser procesada."
    default_code = ErrorCodes.PURCHASE_HAS_NO_DETAILS


class InvoiceNotFoundException(BusinessException):
    default_detail = "La factura especificada no existe."
    default_code = ErrorCodes.INVOICE_NOT_FOUND
    status_code = 404


class InvalidInvoiceStateException(BusinessException):
    default_detail = (
        "El estado actual de la factura no permite realizar esta operación."
    )
    default_code = ErrorCodes.INVALID_INVOICE_STATE


class InvoiceTemplateNotFoundException(BusinessException):
    default_detail = "La plantilla de factura especificada no existe."
    default_code = ErrorCodes.INVOICE_TEMPLATE_NOT_FOUND
    status_code = 404


class InvoiceHasNoItemsException(BusinessException):
    default_detail = "La factura no tiene ítems asociados. No puede ser emitida."
    default_code = ErrorCodes.INVOICE_HAS_NO_ITEMS


class InvalidInvoiceTransitionException(BusinessException):
    default_detail = (
        "La transición de estado solicitada no es válida para esta factura."
    )
    default_code = ErrorCodes.INVALID_INVOICE_TRANSITION


class InvalidSaleStateException(BusinessException):
    default_detail = "El estado actual de la venta no permite realizar esta operacion."
    default_code = ErrorCodes.INVALID_SALE_STATE


class InvalidSaleTransitionException(BusinessException):
    default_detail = "La transacion de estado solicitada no es valida para esta venta."
    default_code = ErrorCodes.INVALID_SALE_TRANSITION


class SaleHasNoDetailsException(BusinessException):
    default_detail = "La venta no tiene detalles asociados. No puede ser procesada."
    default_code = ErrorCodes.SALE_HAS_NO_DETAILS


class CustomerRequiredForFormalInvoiceException(BusinessException):
    default_detail = (
        "La factura formal requiere un cliente válido. "
        "Seleccione un cliente existente y habilitado de la empresa."
    )
    default_code = ErrorCodes.CUSTOMER_REQUIRED_FOR_FORMAL_INVOICE


# ==========================================
# Excepciones de Configuration
# ==========================================
class GlobalParameterAlreadyExistsException(BusinessException):
    default_detail = "El parámetro con esa clave ya existe en el sistema."
    default_code = ErrorCodes.GLOBAL_PARAMETER_ALREADY_EXISTS


class GlobalParameterInactiveException(BusinessException):
    default_detail = "El parámetro ya se encuentra desactivado."
    default_code = ErrorCodes.GLOBAL_PARAMETER_INACTIVE


# ==========================================
# Excepciones de Cash (Caja y Pagos)
# ==========================================
class CashSessionNotFoundException(BusinessException):
    default_detail = "La sesión de caja no existe."
    default_code = ErrorCodes.CASH_SESSION_NOT_FOUND
    status_code = 404


class CashSessionAlreadyOpenException(BusinessException):
    default_detail = "El usuario ya tiene una sesión de caja abierta."
    default_code = ErrorCodes.CASH_SESSION_ALREADY_OPEN


class CashRegisterNotFoundException(BusinessException):
    default_detail = "La caja seleccionada no existe o está inactiva."
    default_code = ErrorCodes.CASH_REGISTER_NOT_FOUND
    status_code = 404


class CashRegisterAlreadyOpenException(BusinessException):
    default_detail = "La caja seleccionada ya está abierta por otro usuario."
    default_code = ErrorCodes.CASH_REGISTER_ALREADY_OPEN


class InvalidCashAmountException(BusinessException):
    default_detail = "El monto ingresado no es válido."
    default_code = ErrorCodes.INVALID_CASH_AMOUNT


class CashSessionClosedException(BusinessException):
    default_detail = "La sesión de caja ya se encuentra cerrada."
    default_code = ErrorCodes.CASH_SESSION_CLOSED


class InsufficientCashException(BusinessException):
    default_detail = "El monto del retiro supera el efectivo disponible en caja."
    default_code = ErrorCodes.INSUFFICIENT_CASH


class PaymentNotFoundException(BusinessException):
    default_detail = "El pago asociado no existe."
    default_code = ErrorCodes.PAYMENT_NOT_FOUND
    status_code = 404


class SaleNotFoundException(BusinessException):
    default_detail = "La venta asociada no existe."
    default_code = ErrorCodes.SALE_NOT_FOUND
    status_code = 404


class InvalidPaymentAmountException(BusinessException):
    default_detail = "El monto del pago debe ser mayor a cero."
    default_code = ErrorCodes.INVALID_PAYMENT_AMOUNT


class AccountLockedException(BusinessException):
    """Se lanza cuando la cuenta esta bloqueada temporalmente."""

    default_detail = "La cuenta está bloqueada temporalmente por demasiados intentos fallidos. Intente más tarde."
    default_code = ErrorCodes.ACCOUNT_LOCKED
    status_code = 403

    def __init__(self, remaining_minutes: int = 15, detail: str = None):
        if detail is None:
            detail = self.default_detail
        super().__init__(detail)
        # Aqui guardamos los datos crudos
        self.extra_data = {"remaining_minutes": remaining_minutes}


# ==========================================
# Excepciones de Finance (Tesorería y Finanzas)
# ==========================================
class FinancialAccountNotFoundException(BusinessException):
    default_detail = "La cuenta financiera especificada no existe o está inactiva."
    default_code = ErrorCodes.FINANCIAL_ACCOUNT_NOT_FOUND
    status_code = 404


class FinancialAccountAlreadyExistsException(BusinessException):
    default_detail = "Ya existe una cuenta financiera activa con ese nombre."
    default_code = ErrorCodes.FINANCIAL_ACCOUNT_ALREADY_EXISTS


class FinancialCategoryNotFoundException(BusinessException):
    default_detail = "La categoría financiera especificada no existe o está inactiva."
    default_code = ErrorCodes.FINANCIAL_CATEGORY_NOT_FOUND
    status_code = 404


class FinancialCategoryAlreadyExistsException(BusinessException):
    default_detail = "Ya existe una categoría financiera activa con ese nombre."
    default_code = ErrorCodes.FINANCIAL_CATEGORY_ALREADY_EXISTS


class FinancialMovementNotFoundException(BusinessException):
    default_detail = "El movimiento financiero especificado no existe o está inactivo."
    default_code = ErrorCodes.FINANCIAL_MOVEMENT_NOT_FOUND
    status_code = 404


class InsufficientAccountFundsException(BusinessException):
    default_detail = (
        "Fondos insuficientes en la cuenta financiera para realizar esta operación."
    )
    default_code = ErrorCodes.INSUFFICIENT_ACCOUNT_FUNDS


class InvalidFinancialAmountException(BusinessException):
    default_detail = "El monto ingresado debe ser estrictamente mayor a cero."
    default_code = ErrorCodes.INVALID_FINANCIAL_AMOUNT


class FinancialMovementAlreadyReversedException(BusinessException):
    default_detail = "El movimiento financiero ya ha sido reversado previamente."
    default_code = ErrorCodes.FINANCIAL_MOVEMENT_ALREADY_REVERSED


class InvalidFinancialMovementStateException(BusinessException):
    default_detail = (
        "El estado actual del movimiento financiero no permite realizar esta operación."
    )
    default_code = ErrorCodes.INVALID_FINANCIAL_MOVEMENT_STATE


class InvalidFinancialMovementTypeException(BusinessException):
    default_detail = "El tipo de movimiento financiero no es válido."
    default_code = ErrorCodes.INVALID_FINANCIAL_MOVEMENT_TYPE


class FinancialTransferNotFoundException(BusinessException):
    default_detail = "La transferencia financiera no existe o está inactiva."
    default_code = ErrorCodes.FINANCIAL_TRANSFER_NOT_FOUND
    status_code = 404


class InvalidFinancialTransferException(BusinessException):
    default_detail = "La cuenta de origen y destino no pueden ser la misma."
    default_code = ErrorCodes.INVALID_FINANCIAL_TRANSFER


class InvalidFinancialTransferStateException(BusinessException):
    default_detail = "El estado actual de la transferencia no permite cancelarla."
    default_code = ErrorCodes.INVALID_FINANCIAL_TRANSFER_STATE


class FinancialReconciliationNotFoundException(BusinessException):
    default_detail = "La conciliación financiera no existe o está inactiva."
    default_code = ErrorCodes.FINANCIAL_RECONCILIATION_NOT_FOUND
    status_code = 404


class FinancialReconciliationAlreadyClosedException(BusinessException):
    default_detail = "La conciliación ya se encuentra cerrada y conciliada."
    default_code = ErrorCodes.FINANCIAL_RECONCILIATION_ALREADY_CLOSED


class InvalidFinancialReconciliationDatesException(BusinessException):
    default_detail = "La fecha de inicio no puede ser posterior a la fecha de corte."
    default_code = ErrorCodes.INVALID_FINANCIAL_RECONCILIATION_DATES


class FinancialAccountInactiveException(BusinessException):
    default_detail = "No es posible realizar esta operación porque la cuenta financiera se encuentra inactiva."
    default_code = ErrorCodes.FINANCIAL_ACCOUNT_INACTIVE
    status_code = 400


class FinancialCategoryInactiveException(BusinessException):
    default_detail = "No es posible realizar esta operación porque la categoría financiera se encuentra inactiva."
    default_code = ErrorCodes.FINANCIAL_CATEGORY_INACTIVE
    status_code = 400


class SoftwareVersionNotFoundException(BusinessException):
    default_detail = "La versión de software especificada no existe."
    default_code = ErrorCodes.SOFTWARE_VERSION_NOT_FOUND
    status_code = 404


class SoftwareVersionAlreadyExistsException(BusinessException):
    default_detail = "Ya existe un registro con este número de versión."
    default_code = ErrorCodes.SOFTWARE_VERSION_ALREADY_EXISTS
    status_code = 400


class SoftwareVersionAlreadyPublishedException(BusinessException):
    default_detail = (
        "La versión ya se encuentra publicada y no puede ser modificada directamente."
    )
    default_code = ErrorCodes.SOFTWARE_VERSION_ALREADY_PUBLISHED
    status_code = 400


class SoftwareVersionInvalidSemverException(BusinessException):
    default_detail = "El formato de versión no es válido. Debe cumplir con el estándar SemVer (MAJOR.MINOR.PATCH)."
    default_code = ErrorCodes.SOFTWARE_VERSION_INVALID_SEMVER
    status_code = 400


class SoftwareVersionDowngradeException(BusinessException):
    default_detail = "La versión a publicar no puede ser menor o igual a la última versión publicada."
    default_code = ErrorCodes.SOFTWARE_VERSION_DOWNGRADE_NOT_ALLOWED
    status_code = 400


class SoftwareVersionCannotWithdrawException(BusinessException):
    default_detail = (
        "Solo se pueden retirar versiones que se encuentren en estado publicado."
    )
    default_code = ErrorCodes.SOFTWARE_VERSION_CANNOT_WITHDRAW
    status_code = 400


class TenantNotFoundException(BusinessException):
    default_detail = "La empresa especificada no existe."
    default_code = ErrorCodes.SAAS_TENANT_NOT_FOUND
    status_code = 404


class SubscriptionNotFoundException(BusinessException):
    default_detail = "La empresa no tiene una suscripción activa."
    default_code = ErrorCodes.SAAS_SUBSCRIPTION_NOT_FOUND
    status_code = 404


class InvalidTenantActionException(BusinessException):
    default_detail = "La acción solicitada no es válida para esta empresa."
    default_code = ErrorCodes.SAAS_INVALID_ACTION
    status_code = 400


class ImpersonationFailedException(BusinessException):
    default_detail = "No fue posible generar el token de soporte."
    default_code = ErrorCodes.SAAS_IMPERSONATION_FAILED
    status_code = 400


class TargetUserNotInTenantException(BusinessException):
    default_detail = "El usuario objetivo no pertenece a la empresa especificada o su membresía no está activa."
    default_code = ErrorCodes.SAAS_TARGET_USER_NOT_IN_TENANT
    status_code = 400


class CannotImpersonateSuperuserException(BusinessException):
    default_detail = "Por motivos de seguridad, no está permitido impersonar a otro Superadministrador."
    default_code = ErrorCodes.SAAS_CANNOT_IMPERSONATE_SUPERUSER
    status_code = 403


class ChainedImpersonationDeniedException(BusinessException):
    default_detail = "No se permiten sesiones de impersonación encadenadas."
    default_code = ErrorCodes.SAAS_CHAINED_IMPERSONATION_DENIED
    status_code = 403
