from decimal import Decimal
from django.db import transaction
from django.core.exceptions import ValidationError
from core.services import log_audit
from .models import Stock, StockMovement, StockTransfer, StockReservation


@transaction.atomic
def post_stock_movement(
    *,
    movement_type,
    item_type,
    internal_location,
    quantity,
    reference_type,
    reference_id,
    product=None,
    raw_material=None,
    posting_key=None,
    notes='',
    user=None,
):
    """
    Centralized, transaction-safe Stock Movement Engine.
    - Prevents double stock posting via unique posting_key.
    - Prevents negative stock balances on OUT / TRANSFER_OUT.
    - Records full Audit Trail.
    """
    qty = Decimal(str(quantity))
    if qty <= Decimal('0.000'):
        raise ValidationError("Quantity must be greater than zero.")

    if item_type == 'PRODUCT' and not product:
        raise ValidationError("Product is required for PRODUCT stock movement.")
    if item_type == 'RAW_MATERIAL' and not raw_material:
        raise ValidationError("Raw Material is required for RAW_MATERIAL stock movement.")

    if posting_key and StockMovement.objects.filter(posting_key=posting_key).exists():
        raise ValidationError(f"Duplicate stock posting blocked for key: {posting_key}")

    warehouse = internal_location.warehouse
    lookup = {
        'item_type': item_type,
        'warehouse': warehouse,
        'internal_location': internal_location,
        'product': product if item_type == 'PRODUCT' else None,
        'raw_material': raw_material if item_type == 'RAW_MATERIAL' else None,
    }

    stock, _ = Stock.objects.select_for_update().get_or_create(
        **lookup,
        defaults={'quantity': Decimal('0.000'), 'reserved_quantity': Decimal('0.000')}
    )

    if movement_type in ('IN', 'TRANSFER_IN'):
        new_balance = stock.quantity + qty
    elif movement_type in ('OUT', 'TRANSFER_OUT'):
        if stock.available_quantity < qty:
            raise ValidationError(
                f"Insufficient available stock. Available: {stock.available_quantity}, Requested: {qty}"
            )
        new_balance = stock.quantity - qty
    elif movement_type == 'ADJUSTMENT':
        new_balance = qty
    else:
        raise ValidationError(f"Invalid movement type: {movement_type}")

    stock.quantity = new_balance
    stock.save(update_fields=['quantity', 'updated_at'])

    movement = StockMovement.objects.create(
        movement_type=movement_type,
        item_type=item_type,
        product=product if item_type == 'PRODUCT' else None,
        raw_material=raw_material if item_type == 'RAW_MATERIAL' else None,
        warehouse=warehouse,
        internal_location=internal_location,
        quantity=qty,
        balance_after=new_balance,
        reference_type=reference_type,
        reference_id=str(reference_id),
        posting_key=posting_key,
        notes=notes,
        created_by=user if (user and user.is_authenticated) else None,
    )

    log_audit(
        user=user,
        action=f"STOCK_{movement_type}",
        model_name='StockMovement',
        object_id=movement.id,
        object_repr=str(movement),
        changes={'quantity': str(qty), 'balance_after': str(new_balance), 'location': internal_location.code},
    )
    return movement


@transaction.atomic
def execute_stock_transfer(
    *,
    item_type,
    from_location,
    to_location,
    quantity,
    product=None,
    raw_material=None,
    notes='',
    user=None,
):
    if from_location.id == to_location.id:
        raise ValidationError("Source and destination locations must be different.")

    transfer = StockTransfer.objects.create(
        item_type=item_type,
        product=product if item_type == 'PRODUCT' else None,
        raw_material=raw_material if item_type == 'RAW_MATERIAL' else None,
        from_location=from_location,
        to_location=to_location,
        quantity=Decimal(str(quantity)),
        notes=notes,
        created_by=user if (user and user.is_authenticated) else None,
    )

    post_stock_movement(
        movement_type='TRANSFER_OUT',
        item_type=item_type,
        product=product,
        raw_material=raw_material,
        internal_location=from_location,
        quantity=quantity,
        reference_type='STOCK_TRANSFER',
        reference_id=transfer.reference_id,
        posting_key=f"TRF_OUT_{transfer.reference_id}",
        notes=f"Transfer to {to_location.code}. {notes}".strip(),
        user=user,
    )

    post_stock_movement(
        movement_type='TRANSFER_IN',
        item_type=item_type,
        product=product,
        raw_material=raw_material,
        internal_location=to_location,
        quantity=quantity,
        reference_type='STOCK_TRANSFER',
        reference_id=transfer.reference_id,
        posting_key=f"TRF_IN_{transfer.reference_id}",
        notes=f"Transfer from {from_location.code}. {notes}".strip(),
        user=user,
    )
    return transfer


@transaction.atomic
def reserve_stock(*, stock_id, quantity, reference_type, reference_id, user=None):
    qty = Decimal(str(quantity))
    if qty <= Decimal('0.000'):
        raise ValidationError("Reservation quantity must be greater than zero.")

    stock = Stock.objects.select_for_update().get(id=stock_id)
    if stock.available_quantity < qty:
        raise ValidationError(f"Insufficient available stock to reserve. Available: {stock.available_quantity}")

    stock.reserved_quantity += qty
    stock.save(update_fields=['reserved_quantity', 'updated_at'])

    return StockReservation.objects.create(
        stock=stock,
        quantity=qty,
        reference_type=reference_type,
        reference_id=str(reference_id),
        status='ACTIVE',
        created_by=user if (user and user.is_authenticated) else None,
    )