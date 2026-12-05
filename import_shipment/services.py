from decimal import Decimal
from django.db import transaction
from django.core.exceptions import ValidationError
from core.services import log_audit
from inventory.services import post_stock_movement
from .models import (
    CommercialInvoice, CommercialInvoiceLine,
    PackingList, PackingListCarton, ShipmentDispatch
)


@transaction.atomic
def create_commercial_invoice_from_order(*, sales_order, invoice_data, user=None):
    """
    Generates a clean, professional Commercial Invoice (and default Packing List) directly from a Sales Order.
    """
    order_lines = list(sales_order.lines.select_related('product', 'design_version'))
    if not order_lines:
        raise ValidationError("Selected Sales Order has no bag design lines.")

    inv = CommercialInvoice.objects.create(
        sales_order=sales_order,
        customer=sales_order.customer,
        invoice_date=invoice_data['invoice_date'],
        due_date=invoice_data.get('due_date'),
        currency=sales_order.currency,
        lc_contract_no=invoice_data.get('lc_contract_no', ''),
        incoterms=invoice_data.get('incoterms', 'FOB'),
        payment_terms=invoice_data.get('payment_terms') or sales_order.payment_terms,
        port_of_loading=invoice_data.get('port_of_loading', 'Chattogram Port, Bangladesh'),
        port_of_discharge=invoice_data.get('port_of_discharge') or sales_order.shipping_destination,
        hs_code_default=invoice_data.get('hs_code_default', '4202.92.00'),
        freight_insurance=Decimal(str(invoice_data.get('freight_insurance', '0.00') or '0.00')),
        notes=invoice_data.get('notes', ''),
        status='ISSUED',
        created_by=user if (user and user.is_authenticated) else None,
    )

    subtotal = Decimal('0.00')
    discount_total = Decimal('0.00')
    total_pcs = Decimal('0.00')

    for sol in order_lines:
        gross = (sol.quantity * sol.unit_price).quantize(Decimal('0.01'))
        net_line = max(gross - sol.discount, Decimal('0.00')).quantize(Decimal('0.01'))
        desc = f"{sol.product.name} ({sol.design_version.version_code})"
        if sol.color:
            desc += f" - Color: {sol.color}"

        CommercialInvoiceLine.objects.create(
            invoice=inv,
            sales_order_line=sol,
            product=sol.product,
            design_version=sol.design_version,
            description=desc,
            hs_code=inv.hs_code_default,
            quantity=sol.quantity,
            unit_price=sol.unit_price,
            line_total=net_line,
        )
        subtotal += gross
        discount_total += sol.discount
        total_pcs += sol.quantity

    inv.subtotal = subtotal
    inv.discount_total = discount_total
    inv.grand_total = max(subtotal - discount_total + inv.freight_insurance, Decimal('0.00')).quantize(Decimal('0.01'))
    inv.save(update_fields=['subtotal', 'discount_total', 'grand_total'])

    # Auto-create initial Packing List linked to this Invoice
    est_cartons = max(int((total_pcs / Decimal('20')).quantize(Decimal('1'))), 1)
    pkl = PackingList.objects.create(
        invoice=inv,
        packing_date=inv.invoice_date,
        total_cartons=est_cartons,
        total_pieces=total_pcs,
        total_net_weight_kg=(total_pcs * Decimal('0.65')).quantize(Decimal('0.01')),
        total_gross_weight_kg=(total_pcs * Decimal('0.72')).quantize(Decimal('0.01')),
        total_cbm=(Decimal(est_cartons) * Decimal('0.108')).quantize(Decimal('0.001')),
        shipping_marks=f"BUYER: {inv.customer.name}\nINV NO: {inv.reference_id}\nDEST: {inv.port_of_discharge or 'N/A'}\nMADE IN BANGLADESH",
    )

    ctn_start = 1
    for inv_line in inv.lines.select_related('product', 'design_version').all():
        c_count = max(int((inv_line.quantity / Decimal('20')).quantize(Decimal('1'))), 1)
        ctn_end = ctn_start + c_count - 1
        PackingListCarton.objects.create(
            packing_list=pkl,
            carton_range=f"CTN {str(ctn_start).zfill(2)} - {str(ctn_end).zfill(2)}",
            product=inv_line.product,
            design_version=inv_line.design_version,
            carton_count=c_count,
            pcs_per_carton=20,
            total_pcs=inv_line.quantity,
            net_weight_kg=(inv_line.quantity * Decimal('0.65')).quantize(Decimal('0.01')),
            gross_weight_kg=(inv_line.quantity * Decimal('0.72')).quantize(Decimal('0.01')),
        )
        ctn_start = ctn_end + 1

    log_audit(user, 'CREATE', 'CommercialInvoice', inv.id, inv.reference_id, {'grand_total': str(inv.grand_total)})
    return inv


@transaction.atomic
def confirm_shipment_dispatch(*, shipment, user=None):
    """
    Confirms factory dispatch of finished bags and automatically deducts Stock OUT from Finished Goods Inventory.
    """
    if shipment.stock_deducted:
        raise ValidationError("Finished goods stock has already been deducted for this shipment.")

    inv_lines = list(shipment.invoice.lines.select_related('product', 'sales_order_line'))
    if not inv_lines:
        raise ValidationError("Linked Commercial Invoice has no product lines to ship.")

    for line in inv_lines:
        if line.quantity <= 0:
            continue

        post_stock_movement(
            movement_type='OUT',
            item_type='PRODUCT',
            product=line.product,
            internal_location=shipment.source_location,
            quantity=line.quantity,
            reference_type='SHIPMENT_DISPATCH',
            reference_id=shipment.reference_id,
            posting_key=f"SHP_{shipment.id}_INVLINE_{line.id}",
            notes=f"Export dispatch against {shipment.invoice.reference_id} (B/L: {shipment.bl_awb_number or 'N/A'})",
            user=user,
        )

        if line.sales_order_line:
            line.sales_order_line.line_status = 'SHIPPED'
            line.sales_order_line.save(update_fields=['line_status'])

    shipment.stock_deducted = True
    shipment.status = 'DISPATCHED'
    shipment.dispatched_by = user if (user and user.is_authenticated) else None
    shipment.save(update_fields=['stock_deducted', 'status', 'dispatched_by'])

    so = shipment.sales_order
    so.status = 'COMPLETED'
    so.save(update_fields=['status', 'updated_at'])

    log_audit(user, 'DISPATCH', 'ShipmentDispatch', shipment.id, shipment.reference_id, {'invoice': shipment.invoice.reference_id})
    return shipment