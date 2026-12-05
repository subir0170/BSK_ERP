from decimal import Decimal
from django.db import transaction
from django.core.exceptions import ValidationError
from core.services import log_audit
from inventory.services import post_stock_movement
from .models import DailyProductionLog


@transaction.atomic
def approve_floor_material_request(*, floor_request, admin_notes='', user=None):
    """
    Step 2: Admin / HR reviews the requested raw materials & stock status and approves for Warehouse issue.
    """
    if floor_request.status != 'PENDING_ADMIN':
        raise ValidationError("Only requests pending Admin/HR approval can be approved.")

    floor_request.status = 'APPROVED_FOR_WAREHOUSE'
    floor_request.admin_notes = admin_notes.strip()
    floor_request.approved_by = user if (user and user.is_authenticated) else None
    floor_request.save(update_fields=['status', 'admin_notes', 'approved_by'])

    log_audit(user, 'APPROVE_FMR', 'FloorMaterialRequest', floor_request.id, floor_request.reference_id)
    return floor_request


@transaction.atomic
def issue_floor_material_request(*, floor_request, user=None):
    """
    Step 3: Warehouse Manager issues the approved raw materials to the Production Line (posts Stock OUT).
    """
    if floor_request.status != 'APPROVED_FOR_WAREHOUSE':
        raise ValidationError("Request must be approved by Admin/HR before Warehouse can issue materials.")

    lines = list(floor_request.lines.select_related('raw_material', 'raw_material__internal_location'))
    if not lines:
        raise ValidationError("No material lines found in this request.")

    wo = floor_request.production_order
    for line in lines:
        if line.requested_quantity <= 0:
            continue

        loc = line.raw_material.internal_location
        post_stock_movement(
            movement_type='OUT',
            item_type='RAW_MATERIAL',
            raw_material=line.raw_material,
            internal_location=loc,
            quantity=line.requested_quantity,
            reference_type='FLOOR_MAT_ISSUE',
            reference_id=floor_request.reference_id,
            posting_key=f"FMR_{floor_request.id}_LINE_{line.id}",
            notes=f"Warehouse issued for {wo.reference_id} ({wo.production_line})",
            user=user,
        )
        line.issued_quantity = line.requested_quantity
        line.save(update_fields=['issued_quantity'])

    floor_request.status = 'ISSUED_TO_LINE'
    floor_request.issued_by = user if (user and user.is_authenticated) else None
    floor_request.save(update_fields=['status', 'issued_by'])

    if wo.status == 'ASSIGNED':
        wo.status = 'IN_PROGRESS'
        wo.save(update_fields=['status', 'updated_at'])

    log_audit(user, 'ISSUE_FMR', 'FloorMaterialRequest', floor_request.id, floor_request.reference_id)
    return floor_request


@transaction.atomic
def record_daily_production_log(*, production_order, log_date, shift_name, good_bags, damaged_bags=Decimal('0.00'), damage_reason='', floor_notes='', user=None):
    """
    Step 4: At Day End, Production Manager records Good Bags + Damaged Bags + Reason.
    Deducts Good Bags from Remaining Target (e.g. 500 - 90 = 410 left) and adds Good Bags to Inventory.
    """
    good_bags = Decimal(str(good_bags))
    damaged_bags = Decimal(str(damaged_bags or '0.00'))

    if good_bags <= 0 and damaged_bags <= 0:
        raise ValidationError("Enter at least one Good Bag or Damaged Bag quantity.")
    if production_order.status in ('COMPLETED', 'CANCELLED'):
        raise ValidationError("This Work Order is already completed or cancelled.")

    log_entry = DailyProductionLog.objects.create(
        production_order=production_order,
        log_date=log_date,
        shift_name=shift_name or 'Day Shift',
        good_bags_produced=max(good_bags, Decimal('0.00')),
        damaged_bags=max(damaged_bags, Decimal('0.00')),
        damage_reason=damage_reason.strip(),
        floor_notes=floor_notes.strip(),
        recorded_by=user if (user and user.is_authenticated) else None,
    )

    if good_bags > 0:
        post_stock_movement(
            movement_type='IN',
            item_type='PRODUCT',
            product=production_order.product,
            internal_location=production_order.destination_location,
            quantity=good_bags,
            reference_type='DAILY_PRODUCTION',
            reference_id=f"{production_order.reference_id} ({log_date})",
            notes=f"Day-end good output from {production_order.production_line} | Damaged: {damaged_bags}",
            user=user,
        )

    production_order.completed_quantity += max(good_bags, Decimal('0.00'))
    production_order.rejected_quantity += max(damaged_bags, Decimal('0.00'))

    if production_order.completed_quantity >= production_order.target_quantity:
        production_order.status = 'COMPLETED'
    else:
        production_order.status = 'IN_PROGRESS'

    production_order.save(update_fields=['completed_quantity', 'rejected_quantity', 'status', 'updated_at'])
    log_audit(
        user, 'DAILY_OUTPUT', 'ProductionOrder', production_order.id,
        production_order.reference_id, {'good': str(good_bags), 'damaged': str(damaged_bags), 'remaining': str(production_order.remaining_quantity)}
    )
    return log_entry