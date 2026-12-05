from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from core.models import Country, Currency
from core.permissions import erp_access_required
from core.services import log_audit
from core.excel_utils import export_queryset_to_excel_csv, parse_uploaded_excel_csv
from inventory.models import RawMaterial, InternalLocation
from sales.models import SalesOrder
from .models import (
    Supplier, MaterialRequisition, MaterialRequisitionLine,
    RequestForQuotation, RFQLine, VendorQuotation, VendorQuotationLine,
    PurchaseOrder, PurchaseOrderLine, GoodsReceiptNote, GoodsReceiptLine
)
from .services import create_purchase_order, award_vendor_quotation, confirm_goods_receipt


def _parse_date(date_str, fallback=None):
    if not date_str:
        return fallback
    try:
        return datetime.strptime(date_str.strip(), '%Y-%m-%d').date()
    except ValueError:
        return fallback


@erp_access_required()
def dashboard_view(request):
    active_suppliers = Supplier.objects.filter(is_active=True).count()
    open_requisitions = MaterialRequisition.objects.filter(status__in=('SUBMITTED', 'APPROVED')).count()
    open_rfqs = RequestForQuotation.objects.filter(status='OPEN').count()
    open_pos = PurchaseOrder.objects.filter(status__in=('DRAFT', 'ISSUED', 'PARTIALLY_RECEIVED')).count()
    total_po_spend = PurchaseOrder.objects.exclude(status='CANCELLED').aggregate(total=Sum('grand_total'))['total'] or Decimal('0.00')
    confirmed_grns = GoodsReceiptNote.objects.filter(status='CONFIRMED').count()

    recent_pos = PurchaseOrder.objects.select_related('supplier', 'currency', 'rfq').prefetch_related('lines').all()[:8]
    recent_grns = GoodsReceiptNote.objects.select_related('purchase_order', 'purchase_order__supplier').prefetch_related('lines').all()[:8]

    return render(request, 'procurement/dashboard.html', {
        'active_app': 'procurement',
        'active_tab': 'dashboard',
        'active_suppliers': active_suppliers,
        'open_requisitions': open_requisitions,
        'open_rfqs': open_rfqs,
        'open_pos': open_pos,
        'total_po_spend': total_po_spend,
        'confirmed_grns': confirmed_grns,
        'recent_pos': recent_pos,
        'recent_grns': recent_grns,
    })


@erp_access_required()
def rfq_tenders_view(request):
    # --- NATIVE EXCEL (.XLSX) EXPORT ---
    if request.GET.get('export') == 'rfqs':
        headers = ['RFQ ID', 'Title', 'RFQ Date', 'Deadline', 'Currency', 'Materials', 'Vendor Quotes', 'Status', 'Winning Supplier', 'Award Reason Note']
        rows = [
            [
                r.reference_id, r.title, r.rfq_date.strftime('%Y-%m-%d'),
                r.submission_deadline.strftime('%Y-%m-%d') if r.submission_deadline else '',
                r.currency.code, r.lines.count(), r.vendor_quotes.count(),
                r.get_status_display(),
                r.awarded_vendor_quote.supplier.name if r.awarded_vendor_quote else '-',
                r.award_reason
            ]
            for r in RequestForQuotation.objects.select_related('currency', 'awarded_vendor_quote', 'awarded_vendor_quote__supplier').prefetch_related('lines', 'vendor_quotes').all()
        ]
        return export_queryset_to_excel_csv('BSK_Multi_Vendor_RFQs', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        # 1. CREATE MULTI-MATERIAL RFQ (RFQ-2026-00001)
        if form_type == 'add_rfq':
            title = request.POST.get('rfq_title', '').strip()
            currency_id = request.POST.get('rfq_currency_id', '').strip()
            so_id = request.POST.get('rfq_so_id', '').strip()
            rfq_date = _parse_date(request.POST.get('rfq_date'), date.today())
            deadline = _parse_date(request.POST.get('rfq_deadline'))
            notes = request.POST.get('rfq_notes', '').strip()

            currency = Currency.objects.filter(id=int(currency_id), is_active=True).first() if currency_id.isdigit() else None
            sales_order = SalesOrder.objects.filter(id=int(so_id)).first() if so_id.isdigit() else None

            mat_ids = request.POST.getlist('rfq_raw_material_id[]')
            qtys = request.POST.getlist('rfq_quantity[]')
            specs = request.POST.getlist('rfq_target_spec[]')

            valid_lines = []
            for idx, m_id in enumerate(mat_ids):
                if not m_id or not m_id.isdigit():
                    continue
                rm = RawMaterial.objects.filter(id=int(m_id), is_active=True).first()
                if not rm:
                    continue
                try:
                    q_val = Decimal(qtys[idx] if idx < len(qtys) and qtys[idx] else '0')
                except (InvalidOperation, ValueError):
                    continue
                if q_val <= 0:
                    continue
                valid_lines.append({
                    'raw_material': rm,
                    'required_quantity': q_val,
                    'target_spec': specs[idx].strip() if idx < len(specs) else '',
                })

            if not title or not currency or not valid_lines:
                messages.error(request, 'RFQ Title, Currency, and at least one Raw Material with quantity > 0 are required.')
                return redirect('procurement:rfq_tenders')

            with transaction.atomic():
                rfq = RequestForQuotation.objects.create(
                    title=title,
                    sales_order=sales_order,
                    rfq_date=rfq_date,
                    submission_deadline=deadline,
                    currency=currency,
                    status='OPEN',
                    notes=notes,
                    created_by=request.user,
                )
                for line in valid_lines:
                    RFQLine.objects.create(
                        rfq=rfq,
                        raw_material=line['raw_material'],
                        required_quantity=line['required_quantity'],
                        target_spec=line['target_spec'],
                    )
                log_audit(request.user, 'CREATE', 'RequestForQuotation', rfq.id, rfq.reference_id)
            messages.success(request, f"RFQ '{rfq.reference_id}' created! Now add 3 or more vendor quotations to compare.")
            return redirect('procurement:rfq_tenders')

        # 2. ADD VENDOR QUOTATION / BID TO RFQ (3+ Vendors)
        elif form_type == 'add_vendor_quote':
            rfq_id = request.POST.get('vq_rfq_id', '').strip()
            supplier_id = request.POST.get('vq_supplier_id', '').strip()
            vendor_ref = request.POST.get('vq_vendor_ref', '').strip()
            delivery_date = _parse_date(request.POST.get('vq_delivery_date'))
            delivery_days_str = request.POST.get('vq_delivery_days', '7').strip() or '7'
            payment_terms = request.POST.get('vq_payment_terms', '').strip()
            vendor_notes = request.POST.get('vq_notes', '').strip()

            rfq = RequestForQuotation.objects.filter(id=int(rfq_id), status='OPEN').first() if rfq_id.isdigit() else None
            supplier = Supplier.objects.filter(id=int(supplier_id), is_active=True).first() if supplier_id.isdigit() else None

            if not rfq or not supplier:
                messages.error(request, 'Valid Open RFQ and Supplier are required.')
                return redirect('procurement:rfq_tenders')

            if VendorQuotation.objects.filter(rfq=rfq, supplier=supplier).exists():
                messages.error(request, f"Supplier '{supplier.name}' has already submitted a quotation for {rfq.reference_id}.")
                return redirect('procurement:rfq_tenders')

            try:
                delivery_days = max(int(delivery_days_str), 1)
            except ValueError:
                delivery_days = 7

            rfq_line_ids = request.POST.getlist('vq_rfq_line_id[]')
            unit_prices = request.POST.getlist('vq_unit_price[]')

            line_entries = []
            total_amount = Decimal('0.00')
            for idx, r_line_id in enumerate(rfq_line_ids):
                if not r_line_id.isdigit():
                    continue
                r_line = RFQLine.objects.select_related('raw_material').filter(id=int(r_line_id), rfq=rfq).first()
                if not r_line:
                    continue
                try:
                    u_price = Decimal(unit_prices[idx] if idx < len(unit_prices) and unit_prices[idx] else '0')
                except (InvalidOperation, ValueError):
                    u_price = Decimal('0.00')
                if u_price <= 0:
                    messages.error(request, f"Please enter a valid positive unit price for {r_line.raw_material.name}.")
                    return redirect('procurement:rfq_tenders')

                l_total = (r_line.required_quantity * u_price).quantize(Decimal('0.01'))
                total_amount += l_total
                line_entries.append({
                    'rfq_line': r_line,
                    'raw_material': r_line.raw_material,
                    'unit_price': u_price,
                    'line_total': l_total,
                })

            if not line_entries:
                messages.error(request, 'No material prices provided.')
                return redirect('procurement:rfq_tenders')

            with transaction.atomic():
                vq = VendorQuotation.objects.create(
                    rfq=rfq,
                    supplier=supplier,
                    vendor_quote_ref=vendor_ref,
                    total_quoted_amount=total_amount,
                    promised_delivery_date=delivery_date,
                    delivery_days=delivery_days,
                    payment_terms=payment_terms or supplier.payment_terms,
                    vendor_notes=vendor_notes,
                    status='SUBMITTED',
                )
                for entry in line_entries:
                    VendorQuotationLine.objects.create(
                        vendor_quote=vq,
                        rfq_line=entry['rfq_line'],
                        raw_material=entry['raw_material'],
                        unit_price=entry['unit_price'],
                        line_total=entry['line_total'],
                    )
                log_audit(request.user, 'CREATE', 'VendorQuotation', vq.id, str(vq))
            messages.success(request, f"Quotation from '{supplier.name}' added to {rfq.reference_id} (Total: {rfq.currency.symbol}{total_amount}).")
            return redirect('procurement:rfq_tenders')

        # 3. ADMIN AWARDS WINNER + SAVES WINNING NOTE + AUTO-CREATES ISSUED PO
        elif form_type == 'award_winner':
            vq_id = request.POST.get('award_vq_id', '').strip()
            award_reason = request.POST.get('award_reason', '').strip()

            if vq_id.isdigit():
                vq = get_object_or_404(VendorQuotation, id=int(vq_id))
                try:
                    po = award_vendor_quotation(
                        vendor_quote=vq,
                        award_reason=award_reason,
                        user=request.user,
                    )
                    messages.success(
                        request,
                        f"Awarded '{vq.supplier.name}' as Winner! Purchase Order '{po.reference_id}' has been automatically issued."
                    )
                    return redirect('procurement:purchase_orders_grn')
                except ValidationError as e:
                    messages.error(request, str(e))
            return redirect('procurement:rfq_tenders')

    rfqs = RequestForQuotation.objects.select_related(
        'currency', 'sales_order', 'awarded_vendor_quote', 'awarded_vendor_quote__supplier', 'awarded_by'
    ).prefetch_related(
        'lines', 'lines__raw_material', 'lines__raw_material__unit',
        'vendor_quotes', 'vendor_quotes__supplier', 'vendor_quotes__lines', 'vendor_quotes__lines__raw_material'
    ).all()

    return render(request, 'procurement/rfq_tenders.html', {
        'active_app': 'procurement',
        'active_tab': 'rfq_tenders',
        'rfqs': rfqs,
        'today_str': date.today().strftime('%Y-%m-%d'),
    })


@erp_access_required()
def purchase_orders_grn_view(request):
    active_ui_tab = request.GET.get('tab', 'pos')

    export_type = request.GET.get('export', '').strip()
    if export_type == 'pos':
        headers = ['PO Number', 'RFQ Ref', 'Supplier', 'Order Date', 'Expected Delivery', 'Currency', 'Incoterms', 'Shipping Mode', 'Grand Total', 'Status']
        rows = [
            [
                po.reference_id, po.rfq.reference_id if po.rfq else '-', po.supplier.name,
                po.order_date.strftime('%Y-%m-%d'),
                po.expected_delivery_date.strftime('%Y-%m-%d') if po.expected_delivery_date else '',
                po.currency.code, po.incoterms, po.shipping_mode, po.grand_total, po.get_status_display()
            ]
            for po in PurchaseOrder.objects.select_related('supplier', 'currency', 'rfq').all()
        ]
        return export_queryset_to_excel_csv('BSK_Purchase_Orders', headers, rows)

    elif export_type == 'grns':
        headers = ['GRN Number', 'PO Number', 'Supplier', 'Receipt Date', 'Challan No', 'QC Status', 'Status', 'Notes']
        rows = [
            [
                g.reference_id, g.purchase_order.reference_id, g.purchase_order.supplier.name,
                g.receipt_date.strftime('%Y-%m-%d'), g.challan_number,
                g.get_qc_status_display(), g.get_status_display(), g.notes
            ]
            for g in GoodsReceiptNote.objects.select_related('purchase_order', 'purchase_order__supplier').all()
        ]
        return export_queryset_to_excel_csv('BSK_Goods_Receipt_Notes', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'add_po':
            supplier_id = request.POST.get('po_supplier_id', '').strip()
            currency_id = request.POST.get('po_currency_id', '').strip()
            mr_id = request.POST.get('po_mr_id', '').strip()
            so_id = request.POST.get('po_so_id', '').strip()
            order_date = _parse_date(request.POST.get('po_date'), date.today())
            expected_delivery = _parse_date(request.POST.get('po_expected_delivery'))
            payment_terms = request.POST.get('po_payment_terms', '').strip()
            incoterms = request.POST.get('po_incoterms', '').strip()
            shipping_mode = request.POST.get('po_shipping_mode', '').strip()
            notes = request.POST.get('po_notes', '').strip()

            supplier = Supplier.objects.filter(id=int(supplier_id), is_active=True).first() if supplier_id.isdigit() else None
            currency = Currency.objects.filter(id=int(currency_id), is_active=True).first() if currency_id.isdigit() else None
            requisition = MaterialRequisition.objects.filter(id=int(mr_id)).first() if mr_id.isdigit() else None
            sales_order = SalesOrder.objects.filter(id=int(so_id)).first() if so_id.isdigit() else None

            mat_ids = request.POST.getlist('po_raw_material_id[]')
            qtys = request.POST.getlist('po_quantity[]')
            prices = request.POST.getlist('po_unit_price[]')
            discounts = request.POST.getlist('po_discount[]')
            taxes = request.POST.getlist('po_tax_percent[]')
            specs = request.POST.getlist('po_spec_note[]')

            lines_data = []
            for idx, m_id in enumerate(mat_ids):
                if not m_id or not m_id.isdigit():
                    continue
                rm = RawMaterial.objects.filter(id=int(m_id), is_active=True).first()
                if not rm:
                    continue
                try:
                    q_val = Decimal(qtys[idx] if idx < len(qtys) and qtys[idx] else '0')
                    p_val = Decimal(prices[idx] if idx < len(prices) and prices[idx] else str(rm.unit_cost))
                    d_val = Decimal(discounts[idx] if idx < len(discounts) and discounts[idx] else '0')
                    t_val = Decimal(taxes[idx] if idx < len(taxes) and taxes[idx] else '0')
                except (InvalidOperation, ValueError):
                    continue
                if q_val <= 0:
                    continue
                lines_data.append({
                    'raw_material': rm,
                    'ordered_quantity': q_val,
                    'unit_price': max(p_val, Decimal('0.00')),
                    'discount': max(d_val, Decimal('0.00')),
                    'tax_percent': max(t_val, Decimal('0.00')),
                    'specification_note': specs[idx].strip() if idx < len(specs) else '',
                })

            if not supplier or not currency or not lines_data:
                messages.error(request, 'Supplier, Currency, and at least one Raw Material line with quantity > 0 are required.')
                return redirect('/procurement/purchase-orders-grn/?tab=pos')

            try:
                po = create_purchase_order(
                    supplier=supplier,
                    order_data={
                        'requisition': requisition, 'sales_order': sales_order,
                        'order_date': order_date, 'expected_delivery_date': expected_delivery,
                        'currency': currency, 'payment_terms': payment_terms,
                        'incoterms': incoterms, 'shipping_mode': shipping_mode, 'notes': notes,
                    },
                    lines_data=lines_data,
                    user=request.user,
                )
                messages.success(request, f"Purchase Order '{po.reference_id}' created with {len(lines_data)} item(s).")
            except ValidationError as e:
                messages.error(request, str(e))
            return redirect('/procurement/purchase-orders-grn/?tab=pos')

        elif form_type == 'issue_po':
            po_id = request.POST.get('po_id', '').strip()
            if po_id.isdigit():
                po = get_object_or_404(PurchaseOrder, id=int(po_id))
                if po.status == 'DRAFT':
                    po.status = 'ISSUED'
                    po.save(update_fields=['status', 'updated_at'])
                    log_audit(request.user, 'ISSUE', 'PurchaseOrder', po.id, po.reference_id)
                    messages.success(request, f"Purchase Order '{po.reference_id}' issued to {po.supplier.name}!")
            return redirect('/procurement/purchase-orders-grn/?tab=pos')

        elif form_type == 'receive_grn':
            po_id = request.POST.get('grn_po_id', '').strip()
            receipt_date = _parse_date(request.POST.get('grn_date'), date.today())
            challan_no = request.POST.get('grn_challan', '').strip()
            vehicle_no = request.POST.get('grn_vehicle', '').strip()
            qc_status = request.POST.get('grn_qc', 'PASSED').strip()
            notes = request.POST.get('grn_notes', '').strip()

            po = PurchaseOrder.objects.filter(id=int(po_id)).first() if po_id.isdigit() else None
            if not po:
                messages.error(request, 'Invalid Purchase Order selected.')
                return redirect('/procurement/purchase-orders-grn/?tab=pos')

            po_line_ids = request.POST.getlist('grn_po_line_id[]')
            recv_qtys = request.POST.getlist('grn_received_qty[]')
            loc_ids = request.POST.getlist('grn_location_id[]')
            batches = request.POST.getlist('grn_batch_no[]')

            valid_items = []
            for idx, line_id in enumerate(po_line_ids):
                if not line_id.isdigit():
                    continue
                po_line = PurchaseOrderLine.objects.select_related('raw_material', 'raw_material__internal_location').filter(
                    id=int(line_id), purchase_order=po
                ).first()
                if not po_line:
                    continue
                try:
                    r_qty = Decimal(recv_qtys[idx] if idx < len(recv_qtys) and recv_qtys[idx] else '0')
                except (InvalidOperation, ValueError):
                    continue
                if r_qty <= 0:
                    continue

                loc_id_str = loc_ids[idx] if idx < len(loc_ids) else ''
                dest_loc = InternalLocation.objects.filter(id=int(loc_id_str), is_active=True).first() if loc_id_str.isdigit() else po_line.raw_material.internal_location

                valid_items.append({
                    'po_line': po_line,
                    'raw_material': po_line.raw_material,
                    'destination_location': dest_loc,
                    'received_quantity': r_qty,
                    'batch_lot_no': batches[idx].strip() if idx < len(batches) else '',
                })

            if not valid_items:
                messages.error(request, 'Enter a positive Received Quantity for at least one material.')
                return redirect('/procurement/purchase-orders-grn/?tab=pos')

            try:
                with transaction.atomic():
                    grn = GoodsReceiptNote.objects.create(
                        purchase_order=po, receipt_date=receipt_date,
                        challan_number=challan_no, vehicle_number=vehicle_no,
                        qc_status=qc_status if qc_status in ('PASSED', 'CONDITIONAL', 'PENDING') else 'PASSED',
                        notes=notes, received_by=request.user,
                    )
                    for item in valid_items:
                        GoodsReceiptLine.objects.create(
                            grn=grn, po_line=item['po_line'],
                            raw_material=item['raw_material'],
                            destination_location=item['destination_location'],
                            received_quantity=item['received_quantity'],
                            batch_lot_no=item['batch_lot_no'],
                        )
                    confirm_goods_receipt(grn=grn, user=request.user)
                messages.success(request, f"GRN '{grn.reference_id}' confirmed! Raw material stock automatically added to Inventory.")
            except ValidationError as e:
                messages.error(request, str(e))
            return redirect('/procurement/purchase-orders-grn/?tab=grns')

    pos = PurchaseOrder.objects.select_related('supplier', 'currency', 'rfq', 'requisition', 'sales_order').prefetch_related(
        'lines', 'lines__raw_material', 'lines__raw_material__unit', 'lines__raw_material__internal_location'
    ).all()
    grns = GoodsReceiptNote.objects.select_related('purchase_order', 'purchase_order__supplier', 'received_by').prefetch_related(
        'lines', 'lines__raw_material', 'lines__destination_location'
    ).all()
    locations = InternalLocation.objects.select_related('warehouse').filter(is_active=True, warehouse__is_active=True)

    return render(request, 'procurement/purchase_orders_grn.html', {
        'active_app': 'procurement',
        'active_tab': 'purchase_orders_grn',
        'active_ui_tab': active_ui_tab,
        'pos': pos,
        'grns': grns,
        'locations': locations,
        'qc_choices': GoodsReceiptNote.QC_CHOICES,
        'today_str': date.today().strftime('%Y-%m-%d'),
    })


@erp_access_required()
def suppliers_requisitions_view(request):
    active_ui_tab = request.GET.get('tab', 'suppliers')

    export_type = request.GET.get('export', '').strip()
    if export_type == 'suppliers':
        headers = [
            'Reference ID', 'Supplier Name', 'Type', 'Material Specialty',
            'Contact Person', 'Phone', 'Email', 'Country', 'Currency',
            'Payment Terms', 'Lead Time (Days)', 'Tax/BIN', 'Bank Details', 'Address', 'Status'
        ]
        rows = [
            [
                s.reference_id, s.name, s.get_supplier_type_display(), s.material_specialty,
                s.contact_person, s.phone, s.email,
                s.country.code if s.country else '',
                s.currency.code if s.currency else '',
                s.payment_terms, s.lead_time_days, s.tax_bin_no, s.bank_details, s.address,
                'Active' if s.is_active else 'Archived'
            ]
            for s in Supplier.objects.select_related('country', 'currency').all()
        ]
        return export_queryset_to_excel_csv('BSK_Suppliers', headers, rows)

    elif export_type == 'suppliers_template':
        headers = [
            'name', 'supplier_type', 'material_specialty', 'contact_person',
            'phone', 'email', 'country_code', 'currency_code', 'payment_terms',
            'lead_time_days', 'tax_bin_no', 'bank_details', 'address'
        ]
        rows = [[
            'Apex Zippers & Accessories Ltd', 'LOCAL', 'YKK Zippers, Sliders, Buckles',
            'Tanvir Ahmed', '+8801711000000', 'sales@apexzippers.com', 'BD', 'BDT',
            'Net 30 Days', '5', 'BIN-00123456', 'City Bank Ltd, A/C: 123456789', 'Gazipur, Dhaka'
        ]]
        return export_queryset_to_excel_csv('Suppliers_Import_Template', headers, rows)

    elif export_type == 'requisitions':
        headers = ['Requisition ID', 'Department', 'Sales Order', 'Req Date', 'Required By', 'Priority', 'Materials Count', 'Status', 'Notes']
        rows = [
            [
                mr.reference_id, mr.department,
                mr.sales_order.reference_id if mr.sales_order else 'General Stock',
                mr.requisition_date.strftime('%Y-%m-%d'),
                mr.required_by_date.strftime('%Y-%m-%d') if mr.required_by_date else '',
                mr.get_priority_display(), mr.lines.count(), mr.get_status_display(), mr.notes
            ]
            for mr in MaterialRequisition.objects.select_related('sales_order').prefetch_related('lines').all()
        ]
        return export_queryset_to_excel_csv('BSK_Material_Requisitions', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'import_suppliers':
            rows = parse_uploaded_excel_csv(request.FILES.get('excel_file'))
            created_count = 0
            with transaction.atomic():
                for r in rows:
                    s_name = r.get('name', '').strip()
                    if not s_name:
                        continue
                    s_type = r.get('supplier_type', 'LOCAL').strip().upper()
                    if s_type not in ('LOCAL', 'IMPORT'):
                        s_type = 'LOCAL'
                    country = Country.objects.filter(code__iexact=r.get('country_code', '')).first()
                    currency = Currency.objects.filter(code__iexact=r.get('currency_code', '')).first()
                    try:
                        lead_days = max(int(r.get('lead_time_days') or 7), 1)
                    except ValueError:
                        lead_days = 7

                    Supplier.objects.create(
                        name=s_name, supplier_type=s_type,
                        material_specialty=r.get('material_specialty', ''),
                        contact_person=r.get('contact_person', ''),
                        phone=r.get('phone', ''), email=r.get('email', ''),
                        country=country, currency=currency,
                        payment_terms=r.get('payment_terms', ''),
                        lead_time_days=lead_days,
                        tax_bin_no=r.get('tax_bin_no', ''),
                        bank_details=r.get('bank_details', ''),
                        address=r.get('address', ''),
                    )
                    created_count += 1
            messages.success(request, f"Successfully imported {created_count} supplier(s) from Excel (.xlsx).")
            return redirect('/procurement/suppliers-requisitions/?tab=suppliers')

        elif form_type in ('add_supplier', 'edit_supplier'):
            sup_id = request.POST.get('sup_id', '').strip()
            name = request.POST.get('sup_name', '').strip()
            supplier_type = request.POST.get('sup_type', 'LOCAL').strip()
            material_specialty = request.POST.get('sup_specialty', '').strip()
            contact_person = request.POST.get('sup_contact', '').strip()
            phone = request.POST.get('sup_phone', '').strip()
            email = request.POST.get('sup_email', '').strip()
            country_id = request.POST.get('sup_country_id', '').strip()
            currency_id = request.POST.get('sup_currency_id', '').strip()
            payment_terms = request.POST.get('sup_payment_terms', '').strip()
            lead_time_str = request.POST.get('sup_lead_time', '7').strip() or '7'
            tax_bin_no = request.POST.get('sup_tax_bin', '').strip()
            bank_details = request.POST.get('sup_bank_details', '').strip()
            address = request.POST.get('sup_address', '').strip()

            if not name:
                messages.error(request, 'Supplier name is required.')
                return redirect('/procurement/suppliers-requisitions/?tab=suppliers')

            if supplier_type not in ('LOCAL', 'IMPORT'):
                supplier_type = 'LOCAL'

            country = Country.objects.filter(id=int(country_id), is_active=True).first() if country_id.isdigit() else None
            currency = Currency.objects.filter(id=int(currency_id), is_active=True).first() if currency_id.isdigit() else None
            try:
                lead_time_days = max(int(lead_time_str), 0)
            except ValueError:
                lead_time_days = 7

            with transaction.atomic():
                if form_type == 'edit_supplier' and sup_id.isdigit():
                    sup = get_object_or_404(Supplier, id=int(sup_id))
                    sup.name = name
                    sup.supplier_type = supplier_type
                    sup.material_specialty = material_specialty
                    sup.contact_person = contact_person
                    sup.phone = phone
                    sup.email = email
                    sup.country = country
                    sup.currency = currency
                    sup.payment_terms = payment_terms
                    sup.lead_time_days = lead_time_days
                    sup.tax_bin_no = tax_bin_no
                    sup.bank_details = bank_details
                    sup.address = address
                    sup.save()
                    log_audit(request.user, 'UPDATE', 'Supplier', sup.id, str(sup))
                    messages.success(request, f"Supplier '{sup.reference_id}' updated successfully.")
                else:
                    sup = Supplier.objects.create(
                        name=name, supplier_type=supplier_type,
                        material_specialty=material_specialty,
                        contact_person=contact_person, phone=phone, email=email,
                        country=country, currency=currency,
                        payment_terms=payment_terms, lead_time_days=lead_time_days,
                        tax_bin_no=tax_bin_no, bank_details=bank_details, address=address
                    )
                    log_audit(request.user, 'CREATE', 'Supplier', sup.id, str(sup))
                    messages.success(request, f"Supplier '{sup.reference_id} - {sup.name}' created successfully.")
            return redirect('/procurement/suppliers-requisitions/?tab=suppliers')

        elif form_type in ('archive_supplier', 'unarchive_supplier'):
            sup_id = request.POST.get('sup_id', '').strip()
            if sup_id.isdigit():
                sup = get_object_or_404(Supplier, id=int(sup_id))
                sup.is_active = (form_type == 'unarchive_supplier')
                sup.save(update_fields=['is_active', 'updated_at'])
                log_audit(request.user, 'RESTORE' if sup.is_active else 'ARCHIVE', 'Supplier', sup.id, str(sup))
                if sup.is_active:
                    messages.success(request, f"Supplier '{sup.reference_id}' restored to Active.")
                else:
                    messages.warning(request, f"Supplier '{sup.reference_id}' archived.")
            return redirect('/procurement/suppliers-requisitions/?tab=suppliers')

        elif form_type == 'add_requisition':
            department = request.POST.get('mr_department', 'Production & Cutting').strip()
            sales_order_id = request.POST.get('mr_sales_order_id', '').strip()
            req_date = _parse_date(request.POST.get('mr_date'), date.today())
            req_by_date = _parse_date(request.POST.get('mr_required_by'))
            priority = request.POST.get('mr_priority', 'NORMAL').strip()
            notes = request.POST.get('mr_notes', '').strip()

            sales_order = SalesOrder.objects.filter(id=int(sales_order_id)).first() if sales_order_id.isdigit() else None
            if priority not in ('NORMAL', 'URGENT', 'CRITICAL'):
                priority = 'NORMAL'

            mat_ids = request.POST.getlist('mr_raw_material_id[]')
            qtys = request.POST.getlist('mr_quantity[]')
            costs = request.POST.getlist('mr_unit_cost[]')
            remarks_list = request.POST.getlist('mr_remarks[]')

            valid_lines = []
            for idx, m_id in enumerate(mat_ids):
                if not m_id or not m_id.isdigit():
                    continue
                rm = RawMaterial.objects.filter(id=int(m_id), is_active=True).first()
                if not rm:
                    continue
                try:
                    q_val = Decimal(qtys[idx] if idx < len(qtys) and qtys[idx] else '0')
                    c_val = Decimal(costs[idx] if idx < len(costs) and costs[idx] else str(rm.unit_cost))
                except (InvalidOperation, ValueError):
                    continue
                if q_val <= 0:
                    continue
                valid_lines.append({
                    'raw_material': rm,
                    'required_quantity': q_val,
                    'estimated_unit_cost': max(c_val, Decimal('0.00')),
                    'remarks': remarks_list[idx].strip() if idx < len(remarks_list) else '',
                })

            if not valid_lines:
                messages.error(request, 'Please add at least one Raw Material with quantity greater than 0.')
                return redirect('/procurement/suppliers-requisitions/?tab=requisitions')

            with transaction.atomic():
                mr = MaterialRequisition.objects.create(
                    department=department or 'Production & Cutting',
                    sales_order=sales_order,
                    requisition_date=req_date,
                    required_by_date=req_by_date,
                    priority=priority,
                    status='APPROVED',
                    notes=notes,
                    requested_by=request.user,
                )
                for line in valid_lines:
                    MaterialRequisitionLine.objects.create(
                        requisition=mr,
                        raw_material=line['raw_material'],
                        required_quantity=line['required_quantity'],
                        estimated_unit_cost=line['estimated_unit_cost'],
                        remarks=line['remarks'],
                    )
                log_audit(request.user, 'CREATE', 'MaterialRequisition', mr.id, mr.reference_id)
            messages.success(request, f"Material Requisition '{mr.reference_id}' created with {len(valid_lines)} item(s).")
            return redirect('/procurement/suppliers-requisitions/?tab=requisitions')

    suppliers = Supplier.objects.select_related('country', 'currency').all()
    requisitions = MaterialRequisition.objects.select_related('sales_order', 'requested_by').prefetch_related(
        'lines', 'lines__raw_material', 'lines__raw_material__unit'
    ).all()

    return render(request, 'procurement/suppliers_requisitions.html', {
        'active_app': 'procurement',
        'active_tab': 'suppliers_requisitions',
        'active_ui_tab': active_ui_tab,
        'suppliers': suppliers,
        'requisitions': requisitions,
        'supplier_types': Supplier.SUPPLIER_TYPES,
        'priority_choices': MaterialRequisition.PRIORITY_CHOICES,
        'today_str': date.today().strftime('%Y-%m-%d'),
    })