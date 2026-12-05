from datetime import date
from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from django.core.exceptions import ValidationError
from core.services import log_audit
from inventory.services import post_stock_movement
from .models import (
    PurchaseOrder, PurchaseOrderLine, GoodsReceiptNote, GoodsReceiptLine
)


@transaction.atomic
def create_purchase_order(*, supplier, order_data, lines_data, user=None):
    if not lines_data:
        raise ValidationError("A Purchase Order must contain at least one Raw Material line.")

    po = PurchaseOrder.objects.create(
        supplier=supplier,
        rfq=order_data.get('rfq'),
        requisition=order_data.get('requisition'),
        sales_order=order_data.get('sales_order'),
        order_date=order_data['order_date'],
        expected_delivery_date=order_data.get('expected_delivery_date'),
        currency=order_data['currency'],
        payment_terms=order_data.get('payment_terms') or supplier.payment_terms,
        incoterms=order_data.get('incoterms', ''),
        shipping_mode=order_data.get('shipping_mode', ''),
        notes=order_data.get('notes', ''),
        status=order_data.get('status', 'DRAFT'),
        created_by=user if (user and user.is_authenticated) else None,
    )

    subtotal = Decimal('0.00')
    discount_total = Decimal('0.00')
    tax_total = Decimal('0.00')
    grand_total = Decimal('0.00')

    for item in lines_data:
        qty = Decimal(str(item['ordered_quantity']))
        price = Decimal(str(item['unit_price']))
        disc = Decimal(str(item.get('discount', '0.00') or '0.00'))
        tax_pct = Decimal(str(item.get('tax_percent', '0.00') or '0.00'))

        if qty <= 0 or price < 0:
            raise ValidationError("Ordered quantity must be > 0 and price cannot be negative.")

        gross = (qty * price).quantize(Decimal('0.01'))
        taxable = max(gross - disc, Decimal('0.00'))
        tax_amt = ((taxable * tax_pct) / Decimal('100.00')).quantize(Decimal('0.01'))
        line_total = (taxable + tax_amt).quantize(Decimal('0.01'))

        PurchaseOrderLine.objects.create(
            purchase_order=po,
            raw_material=item['raw_material'],
            ordered_quantity=qty,
            unit_price=price,
            discount=disc,
            tax_percent=tax_pct,
            line_total=line_total,
            specification_note=item.get('specification_note', ''),
        )

        subtotal += gross
        discount_total += disc
        tax_total += tax_amt
        grand_total += line_total

    po.subtotal = subtotal
    po.discount_total = discount_total
    po.tax_total = tax_total
    po.grand_total = grand_total
    po.save(update_fields=['subtotal', 'discount_total', 'tax_total', 'grand_total', 'updated_at'])

    if po.requisition and po.requisition.status == 'APPROVED':
        po.requisition.status = 'PO_CREATED'
        po.requisition.save(update_fields=['status'])

    log_audit(user, 'CREATE', 'PurchaseOrder', po.id, po.reference_id, {'grand_total': str(grand_total)})
    return po


@transaction.atomic
def award_vendor_quotation(*, vendor_quote, award_reason, user=None):
    """
    Admin awards a VendorQuotation as WINNER, records why they won, marks others NOT_SELECTED,
    and automatically generates an ISSUED PurchaseOrder ready for Inventory GRN delivery.
    """
    rfq = vendor_quote.rfq
    if rfq.status != 'OPEN':
        raise ValidationError("This RFQ has already been awarded or closed.")
    if not award_reason or not award_reason.strip():
        raise ValidationError("Admin must provide a reason note explaining why this vendor won.")

    # 1. Mark winner and other quotes
    rfq.vendor_quotes.exclude(id=vendor_quote.id).update(status='NOT_SELECTED')
    vendor_quote.status = 'WINNER'
    vendor_quote.save(update_fields=['status'])

    rfq.status = 'AWARDED'
    rfq.awarded_vendor_quote = vendor_quote
    rfq.award_reason = award_reason.strip()
    rfq.awarded_by = user if (user and user.is_authenticated) else None
    rfq.awarded_at = timezone.now()
    rfq.save(update_fields=['status', 'awarded_vendor_quote', 'award_reason', 'awarded_by', 'awarded_at'])

    # 2. Automatically generate ISSUED PurchaseOrder from winning quote lines
    lines_data = []
    for vql in vendor_quote.lines.select_related('rfq_line', 'raw_material'):
        lines_data.append({
            'raw_material': vql.raw_material,
            'ordered_quantity': vql.rfq_line.required_quantity,
            'unit_price': vql.unit_price,
            'specification_note': vql.rfq_line.target_spec,
        })

    po = create_purchase_order(
        supplier=vendor_quote.supplier,
        order_data={
            'rfq': rfq,
            'sales_order': rfq.sales_order,
            'order_date': date.today(),
            'expected_delivery_date': vendor_quote.promised_delivery_date,
            'currency': rfq.currency,
            'payment_terms': vendor_quote.payment_terms or vendor_quote.supplier.payment_terms,
            'status': 'ISSUED',
            'notes': f"Awarded via {rfq.reference_id}. Award Note: {award_reason.strip()}",
        },
        lines_data=lines_data,
        user=user,
    )

    log_audit(user, 'AWARD_RFQ', 'RequestForQuotation', rfq.id, rfq.reference_id, {'winner': vendor_quote.supplier.name, 'po': po.reference_id})
    return po


@transaction.atomic
def confirm_goods_receipt(*, grn, user=None):
    if grn.status != 'DRAFT':
        raise ValidationError("Only DRAFT GRNs can be confirmed.")

    grn_lines = list(grn.lines.select_related('po_line', 'raw_material', 'destination_location'))
    if not grn_lines:
        raise ValidationError("GRN has no material lines to receive.")

    for line in grn_lines:
        if line.received_quantity <= 0:
            raise ValidationError(f"Received quantity for {line.raw_material.name} must be greater than zero.")

        post_stock_movement(
            movement_type='IN',
            item_type='RAW_MATERIAL',
            raw_material=line.raw_material,
            internal_location=line.destination_location,
            quantity=line.received_quantity,
            reference_type='GRN',
            reference_id=grn.reference_id,
            posting_key=f"GRN_{grn.id}_LINE_{line.id}",
            notes=f"Received against {grn.purchase_order.reference_id} (Challan: {grn.challan_number or 'N/A'})",
            user=user,
        )

        po_line = line.po_line
        po_line.received_quantity += line.received_quantity
        po_line.save(update_fields=['received_quantity'])

    grn.status = 'CONFIRMED'
    grn.save(update_fields=['status'])

    po = grn.purchase_order
    all_lines = list(po.lines.all())
    if all(l.received_quantity >= l.ordered_quantity for l in all_lines):
        po.status = 'RECEIVED'
    else:
        po.status = 'PARTIALLY_RECEIVED'
    po.save(update_fields=['status', 'updated_at'])

    log_audit(user, 'CONFIRM', 'GoodsReceiptNote', grn.id, grn.reference_id, {'po': po.reference_id})
    return grn