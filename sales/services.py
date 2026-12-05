from decimal import Decimal
from django.db import transaction
from django.core.exceptions import ValidationError
from core.services import log_audit
from .models import (
    BagDesignVersion, DesignSpecification, SalesOrder, SalesOrderLine,
    SampleApproval
)


def calculate_line_financials(quantity, unit_price, discount=Decimal('0.00'), tax_percent=Decimal('0.00')):
    qty = Decimal(str(quantity))
    price = Decimal(str(unit_price))
    disc = Decimal(str(discount or '0.00'))
    tax_pct = Decimal(str(tax_percent or '0.00'))

    if qty <= 0:
        raise ValidationError("Quantity must be greater than zero.")
    if price < 0 or disc < 0 or tax_pct < 0:
        raise ValidationError("Price, discount, and tax cannot be negative.")

    gross = qty * price
    taxable = max(gross - disc, Decimal('0.00'))
    tax_amt = (taxable * tax_pct) / Decimal('100.00')
    line_total = (taxable + tax_amt).quantize(Decimal('0.01'))
    return {
        'gross': gross.quantize(Decimal('0.01')),
        'discount': disc.quantize(Decimal('0.01')),
        'tax_amount': tax_amt.quantize(Decimal('0.01')),
        'line_total': line_total,
    }


def build_design_snapshot(design_version):
    """
    Creates an immutable JSON snapshot of a BagDesignVersion's specification.
    """
    spec = getattr(design_version, 'specification', None)
    return {
        'design_ref': design_version.design.reference_id,
        'design_name': design_version.design.name,
        'version_code': design_version.version_code,
        'version_number': design_version.version_number,
        'dimensions': spec.dimensions if spec else '',
        'material_specification': spec.material_specification if spec else '',
        'color_specification': spec.color_specification if spec else '',
        'fabric_type': spec.fabric_type if spec else '',
        'zipper_specification': spec.zipper_specification if spec else '',
        'pocket_details': spec.pocket_details if spec else '',
        'logo_branding': spec.logo_branding if spec else '',
        'stitching_requirements': spec.stitching_requirements if spec else '',
        'accessories': spec.accessories if spec else '',
        'packaging_instructions': spec.packaging_instructions if spec else '',
        'design_notes': spec.design_notes if spec else '',
    }


@transaction.atomic
def create_design_version(*, design, spec_data, change_note='', status='APPROVED', user=None):
    """
    Creates a new immutable version (V01, V02, ...) without overwriting previous versions.
    """
    last_ver = design.versions.order_by('-version_number').first()
    next_num = (last_ver.version_number + 1) if last_ver else 1

    version = BagDesignVersion.objects.create(
        design=design,
        version_number=next_num,
        status=status,
        change_note=change_note,
        created_by=user if (user and user.is_authenticated) else None,
    )

    DesignSpecification.objects.create(
        design_version=version,
        dimensions=spec_data.get('dimensions', ''),
        material_specification=spec_data.get('material_specification', ''),
        color_specification=spec_data.get('color_specification', ''),
        fabric_type=spec_data.get('fabric_type', ''),
        zipper_specification=spec_data.get('zipper_specification', ''),
        pocket_details=spec_data.get('pocket_details', ''),
        logo_branding=spec_data.get('logo_branding', ''),
        stitching_requirements=spec_data.get('stitching_requirements', ''),
        accessories=spec_data.get('accessories', ''),
        packaging_instructions=spec_data.get('packaging_instructions', ''),
        design_notes=spec_data.get('design_notes', ''),
    )

    log_audit(user, 'CREATE', 'BagDesignVersion', version.id, version.version_code)
    return version


@transaction.atomic
def create_multi_design_sales_order(*, customer, order_data, lines_data, user=None):
    """
    Creates a SalesOrder with multiple Bag Types and multiple Bag Designs.
    Recalculates all financials strictly on the backend.
    """
    if not lines_data:
        raise ValidationError("A Sales Order must contain at least one Bag Design line.")

    order = SalesOrder.objects.create(
        customer=customer,
        order_date=order_data['order_date'],
        expected_delivery_date=order_data.get('expected_delivery_date'),
        payment_terms=order_data.get('payment_terms', ''),
        currency=order_data['currency'],
        shipping_destination=order_data.get('shipping_destination', ''),
        notes=order_data.get('notes', ''),
        status='DRAFT',
        created_by=user if (user and user.is_authenticated) else None,
    )

    subtotal = Decimal('0.00')
    discount_total = Decimal('0.00')
    tax_total = Decimal('0.00')
    grand_total = Decimal('0.00')

    for line in lines_data:
        fin = calculate_line_financials(
            quantity=line['quantity'],
            unit_price=line['unit_price'],
            discount=line.get('discount', Decimal('0.00')),
            tax_percent=line.get('tax_percent', Decimal('0.00')),
        )
        require_sample = line.get('require_sample_approval', True)
        sample_status = 'PENDING' if require_sample else 'NOT_REQUIRED'

        SalesOrderLine.objects.create(
            sales_order=order,
            product=line['product'],
            bag_design=line['bag_design'],
            design_version=line['design_version'],
            specification_snapshot=build_design_snapshot(line['design_version']),
            quantity=Decimal(str(line['quantity'])),
            unit_price=Decimal(str(line['unit_price'])),
            discount=fin['discount'],
            tax_percent=Decimal(str(line.get('tax_percent', '0.00'))),
            line_total=fin['line_total'],
            color=line.get('color', ''),
            size=line.get('size', ''),
            custom_requirements=line.get('custom_requirements', ''),
            artwork_reference=line.get('artwork_reference', ''),
            require_sample_approval=require_sample,
            sample_approval_status=sample_status,
            delivery_date=line.get('delivery_date'),
        )

        subtotal += fin['gross']
        discount_total += fin['discount']
        tax_total += fin['tax_amount']
        grand_total += fin['line_total']

    order.subtotal = subtotal
    order.discount_total = discount_total
    order.tax_total = tax_total
    order.grand_total = grand_total
    order.save(update_fields=['subtotal', 'discount_total', 'tax_total', 'grand_total', 'updated_at'])

    log_audit(user, 'CREATE', 'SalesOrder', order.id, order.reference_id, {'lines': len(lines_data), 'grand_total': str(grand_total)})
    return order


@transaction.atomic
def confirm_sales_order(*, sales_order, user=None):
    if sales_order.status != 'DRAFT':
        raise ValidationError("Only DRAFT Sales Orders can be confirmed.")
    if not sales_order.lines.exists():
        raise ValidationError("Cannot confirm a Sales Order with no lines.")

    for line in sales_order.lines.select_related('design_version', 'design_version__specification'):
        line.specification_snapshot = build_design_snapshot(line.design_version)
        line.save(update_fields=['specification_snapshot'])

    sales_order.status = 'CONFIRMED'
    sales_order.save(update_fields=['status', 'updated_at'])
    log_audit(user, 'CONFIRM', 'SalesOrder', sales_order.id, sales_order.reference_id)
    return sales_order


@transaction.atomic
def approve_sample_request(*, sample_request, approval_status, approval_note='', user=None):
    if approval_status not in ('APPROVED', 'REJECTED'):
        raise ValidationError("Approval status must be APPROVED or REJECTED.")

    approval, _ = SampleApproval.objects.update_or_create(
        sample_request=sample_request,
        defaults={
            'approval_status': approval_status,
            'approval_note': approval_note,
            'approved_by': user if (user and user.is_authenticated) else None,
        }
    )

    sample_request.status = approval_status
    sample_request.save(update_fields=['status'])

    if sample_request.sales_order_line:
        line = sample_request.sales_order_line
        line.sample_approval_status = approval_status
        line.save(update_fields=['sample_approval_status'])

    log_audit(user, f"SAMPLE_{approval_status}", 'SampleRequest', sample_request.id, sample_request.reference_id)
    return approval


def can_start_mass_production(sales_order_line):
    """
    Production Gate: Blocks mass production if Sample Approval is required and not yet APPROVED.
    """
    if sales_order_line.sales_order.status not in ('CONFIRMED', 'IN_PRODUCTION', 'PARTIALLY_SHIPPED'):
        return False, "Sales Order must be CONFIRMED before starting production."
    if sales_order_line.require_sample_approval and sales_order_line.sample_approval_status != 'APPROVED':
        return False, "Client Sample Approval is required before starting mass production."
    return True, "Ready for production."