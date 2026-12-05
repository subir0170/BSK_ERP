from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Sum
from core.models import Company
from core.permissions import erp_access_required
from core.services import log_audit
from core.excel_utils import export_queryset_to_excel_csv
from inventory.models import InternalLocation
from sales.models import SalesOrder
from .models import CommercialInvoice, PackingList, ShipmentDispatch
from .services import create_commercial_invoice_from_order, confirm_shipment_dispatch


def _parse_date(date_str, fallback=None):
    if not date_str:
        return fallback
    try:
        return datetime.strptime(date_str.strip(), '%Y-%m-%d').date()
    except ValueError:
        return fallback


@erp_access_required()
def dashboard_view(request):
    total_invoices = CommercialInvoice.objects.exclude(status='CANCELLED').count()
    total_export_value = CommercialInvoice.objects.exclude(status='CANCELLED').aggregate(
        total=Sum('grand_total')
    )['total'] or Decimal('0.00')
    active_shipments = ShipmentDispatch.objects.exclude(status='DELIVERED').count()
    delivered_shipments = ShipmentDispatch.objects.filter(status='DELIVERED').count()

    recent_invoices = CommercialInvoice.objects.select_related('customer', 'sales_order', 'currency').all()[:6]
    recent_shipments = ShipmentDispatch.objects.select_related('invoice', 'invoice__customer', 'sales_order', 'source_location').all()[:6]

    return render(request, 'import_shipment/dashboard.html', {
        'active_app': 'import_shipment',
        'active_tab': 'dashboard',
        'total_invoices': total_invoices,
        'total_export_value': total_export_value,
        'active_shipments': active_shipments,
        'delivered_shipments': delivered_shipments,
        'recent_invoices': recent_invoices,
        'recent_shipments': recent_shipments,
    })


@erp_access_required()
def shipments_dispatch_view(request):
    # --- NATIVE EXCEL (.XLSX) EXPORT ---
    if request.GET.get('export') == 'shipments':
        headers = [
            'Shipment ID', 'Invoice No', 'Sales Order', 'Buyer',
            'Dispatch Date', 'Shipping Mode', 'Carrier / Forwarder',
            'B/L or AWB No', 'Container / Vehicle', 'ETD', 'ETA', 'Status'
        ]
        rows = [
            [
                s.reference_id, s.invoice.reference_id, s.sales_order.reference_id,
                s.invoice.customer.name, s.dispatch_date.strftime('%Y-%m-%d'),
                s.get_shipping_mode_display(), s.carrier_forwarder, s.bl_awb_number,
                s.container_vehicle_no,
                s.etd_date.strftime('%Y-%m-%d') if s.etd_date else '',
                s.eta_date.strftime('%Y-%m-%d') if s.eta_date else '',
                s.get_status_display()
            ]
            for s in ShipmentDispatch.objects.select_related('invoice', 'invoice__customer', 'sales_order').all()
        ]
        return export_queryset_to_excel_csv('BSK_Export_Shipments', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        # 1. SCHEDULE NEW SHIPMENT DISPATCH (SHP-2026-00001)
        if form_type == 'create_shipment':
            inv_id = request.POST.get('shp_invoice_id', '').strip()
            loc_id = request.POST.get('shp_location_id', '').strip()
            dispatch_date = _parse_date(request.POST.get('shp_date'), date.today())
            mode = request.POST.get('shp_mode', 'SEA_FCL').strip()
            carrier = request.POST.get('shp_carrier', '').strip()
            bl_awb = request.POST.get('shp_bl_awb', '').strip()
            container_no = request.POST.get('shp_container', '').strip()
            etd = _parse_date(request.POST.get('shp_etd'))
            eta = _parse_date(request.POST.get('shp_eta'))
            notes = request.POST.get('shp_notes', '').strip()

            invoice = CommercialInvoice.objects.select_related('sales_order').filter(id=int(inv_id)).first() if inv_id.isdigit() else None
            source_loc = InternalLocation.objects.filter(id=int(loc_id), is_active=True).first() if loc_id.isdigit() else None

            if not invoice or not source_loc:
                messages.error(request, 'Valid Commercial Invoice and Finished Goods Source Location are required.')
                return redirect('import_shipment:shipments_dispatch')

            shp = ShipmentDispatch.objects.create(
                invoice=invoice,
                sales_order=invoice.sales_order,
                source_location=source_loc,
                dispatch_date=dispatch_date,
                shipping_mode=mode if mode in dict(ShipmentDispatch.SHIPPING_MODES) else 'SEA_FCL',
                carrier_forwarder=carrier,
                bl_awb_number=bl_awb,
                container_vehicle_no=container_no,
                etd_date=etd,
                eta_date=eta,
                status='PREPARING',
                notes=notes,
            )
            log_audit(request.user, 'CREATE', 'ShipmentDispatch', shp.id, shp.reference_id)
            messages.success(request, f"Shipment '{shp.reference_id}' prepared! Click 'Confirm Dispatch' when container/truck leaves factory.")
            return redirect('import_shipment:shipments_dispatch')

        # 2. CONFIRM DISPATCH & AUTOMATICALLY DEDUCT FINISHED BAGS FROM INVENTORY
        elif form_type == 'confirm_dispatch':
            shp_id = request.POST.get('shp_id', '').strip()
            if shp_id.isdigit():
                shp = get_object_or_404(ShipmentDispatch, id=int(shp_id))
                try:
                    confirm_shipment_dispatch(shipment=shp, user=request.user)
                    messages.success(
                        request,
                        f"Shipment '{shp.reference_id}' Dispatched! Finished bags automatically deducted from Inventory Stock."
                    )
                except ValidationError as e:
                    messages.error(request, str(e.message if hasattr(e, 'message') else e))
            return redirect('import_shipment:shipments_dispatch')

        # 3. MARK SHIPMENT DELIVERED TO BUYER
        elif form_type == 'mark_delivered':
            shp_id = request.POST.get('shp_id', '').strip()
            if shp_id.isdigit():
                shp = get_object_or_404(ShipmentDispatch, id=int(shp_id))
                shp.status = 'DELIVERED'
                shp.save(update_fields=['status'])
                log_audit(request.user, 'DELIVERED', 'ShipmentDispatch', shp.id, shp.reference_id)
                messages.success(request, f"Shipment '{shp.reference_id}' marked as Delivered to Buyer!")
            return redirect('import_shipment:shipments_dispatch')

    shipments = ShipmentDispatch.objects.select_related(
        'invoice', 'invoice__customer', 'sales_order', 'source_location', 'source_location__warehouse'
    ).all()

    return render(request, 'import_shipment/shipments_dispatch.html', {
        'active_app': 'import_shipment',
        'active_tab': 'shipments_dispatch',
        'shipments': shipments,
        'shipping_modes': ShipmentDispatch.SHIPPING_MODES,
        'today_str': date.today().strftime('%Y-%m-%d'),
    })


@erp_access_required()
def invoices_packing_view(request):
    active_ui_tab = request.GET.get('tab', 'invoices')

    export_type = request.GET.get('export', '').strip()
    if export_type == 'invoices':
        headers = [
            'Invoice No', 'Sales Order', 'Customer', 'Invoice Date',
            'L/C or Contract No', 'Incoterms', 'Port of Loading',
            'Port of Discharge', 'Currency', 'Grand Total', 'Status'
        ]
        rows = [
            [
                inv.reference_id, inv.sales_order.reference_id, inv.customer.name,
                inv.invoice_date.strftime('%Y-%m-%d'), inv.lc_contract_no,
                inv.incoterms, inv.port_of_loading, inv.port_of_discharge,
                inv.currency.code, inv.grand_total, inv.get_status_display()
            ]
            for inv in CommercialInvoice.objects.select_related('sales_order', 'customer', 'currency').all()
        ]
        return export_queryset_to_excel_csv('BSK_Commercial_Invoices', headers, rows)

    elif export_type == 'packing_lists':
        headers = ['Packing List ID', 'Invoice No', 'Customer', 'Packing Date', 'Total Cartons', 'Total Pcs', 'Net Weight (kg)', 'Gross Weight (kg)', 'Total CBM']
        rows = [
            [
                p.reference_id, p.invoice.reference_id, p.invoice.customer.name,
                p.packing_date.strftime('%Y-%m-%d'), p.total_cartons, p.total_pieces,
                p.total_net_weight_kg, p.total_gross_weight_kg, p.total_cbm
            ]
            for p in PackingList.objects.select_related('invoice', 'invoice__customer').all()
        ]
        return export_queryset_to_excel_csv('BSK_Packing_Lists', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'create_invoice':
            so_id = request.POST.get('inv_so_id', '').strip()
            inv_date = _parse_date(request.POST.get('inv_date'), date.today())
            due_date = _parse_date(request.POST.get('inv_due_date'))
            lc_no = request.POST.get('inv_lc_no', '').strip()
            incoterms = request.POST.get('inv_incoterms', 'FOB').strip()
            payment_terms = request.POST.get('inv_payment_terms', '').strip()
            pol = request.POST.get('inv_pol', 'Chattogram Port, Bangladesh').strip()
            pod = request.POST.get('inv_pod', '').strip()
            hs_code = request.POST.get('inv_hs_code', '4202.92.00').strip()
            freight_str = request.POST.get('inv_freight', '0.00').strip() or '0.00'
            notes = request.POST.get('inv_notes', '').strip()

            sales_order = SalesOrder.objects.select_related('customer', 'currency').filter(id=int(so_id)).first() if so_id.isdigit() else None
            if not sales_order:
                messages.error(request, 'Please select a valid Sales Order.')
                return redirect('/import-shipment/invoices-packing/?tab=invoices')

            try:
                freight_amt = max(Decimal(freight_str), Decimal('0.00'))
            except (InvalidOperation, ValueError):
                freight_amt = Decimal('0.00')

            try:
                inv = create_commercial_invoice_from_order(
                    sales_order=sales_order,
                    invoice_data={
                        'invoice_date': inv_date, 'due_date': due_date,
                        'lc_contract_no': lc_no, 'incoterms': incoterms,
                        'payment_terms': payment_terms, 'port_of_loading': pol,
                        'port_of_discharge': pod, 'hs_code_default': hs_code or '4202.92.00',
                        'freight_insurance': freight_amt, 'notes': notes,
                    },
                    user=request.user,
                )
                messages.success(request, f"Commercial Invoice '{inv.reference_id}' and Packing List generated successfully!")
            except ValidationError as e:
                messages.error(request, str(e.message if hasattr(e, 'message') else e))
            return redirect('/import-shipment/invoices-packing/?tab=invoices')

        elif form_type == 'mark_paid':
            inv_id = request.POST.get('inv_id', '').strip()
            if inv_id.isdigit():
                inv = get_object_or_404(CommercialInvoice, id=int(inv_id))
                inv.status = 'PAID'
                inv.save(update_fields=['status'])
                messages.success(request, f"Invoice '{inv.reference_id}' marked as Payment Received!")
            return redirect('/import-shipment/invoices-packing/?tab=invoices')

    invoices = CommercialInvoice.objects.select_related('sales_order', 'customer', 'currency').prefetch_related('lines').all()
    packing_lists = PackingList.objects.select_related('invoice', 'invoice__customer').prefetch_related('cartons', 'cartons__product', 'cartons__design_version').all()

    return render(request, 'import_shipment/invoices_packing.html', {
        'active_app': 'import_shipment',
        'active_tab': 'invoices_packing',
        'active_ui_tab': active_ui_tab,
        'invoices': invoices,
        'packing_lists': packing_lists,
        'incoterms_choices': CommercialInvoice.INCOTERMS_CHOICES,
        'today_str': date.today().strftime('%Y-%m-%d'),
    })


@erp_access_required()
def invoice_print_view(request, inv_id):
    invoice = get_object_or_404(
        CommercialInvoice.objects.select_related('sales_order', 'customer', 'customer__country', 'currency', 'packing_list').prefetch_related('lines'),
        id=inv_id
    )
    company = Company.objects.first()
    return render(request, 'import_shipment/invoice_print.html', {
        'invoice': invoice,
        'company': company,
    })