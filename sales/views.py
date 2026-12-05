import os
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from core.models import Country, Currency, GlobalSetting
from core.permissions import erp_access_required
from core.services import log_audit
from core.excel_utils import export_queryset_to_excel_csv, parse_uploaded_excel_csv
from inventory.models import Product
from .models import (
    Customer, Lead, BagDesign, BagDesignVersion,
    DesignAttachment, Quotation, QuotationLine,
    SalesOrder, SalesOrderLine, SampleRequest, DeliveryPlan
)
from .services import (
    create_design_version, create_multi_design_sales_order,
    confirm_sales_order, approve_sample_request, calculate_line_financials
)

ALLOWED_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}
ALLOWED_ATTACHMENT_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.pdf', '.ai', '.eps', '.svg'}
MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB


def validate_uploaded_file(uploaded_file, allowed_exts=ALLOWED_IMAGE_EXTENSIONS):
    if not uploaded_file:
        return None
    ext = os.path.splitext(uploaded_file.name)[1].lower()
    if ext not in allowed_exts:
        return f"Invalid file format ({ext}). Allowed: {', '.join(sorted(allowed_exts))}"
    if uploaded_file.size > MAX_FILE_SIZE_BYTES:
        return "File size must be under 10 MB."
    return None


def _parse_date(date_str, fallback=None):
    if not date_str:
        return fallback
    try:
        return datetime.strptime(date_str.strip(), '%Y-%m-%d').date()
    except ValueError:
        return fallback


def _extract_order_lines_from_post(request):
    version_ids = request.POST.getlist('line_version_id[]')
    quantities = request.POST.getlist('line_quantity[]')
    unit_prices = request.POST.getlist('line_unit_price[]')
    discounts = request.POST.getlist('line_discount[]')
    tax_percents = request.POST.getlist('line_tax_percent[]')
    colors = request.POST.getlist('line_color[]')
    sizes = request.POST.getlist('line_size[]')
    deliveries = request.POST.getlist('line_delivery_date[]')
    sample_reqs = request.POST.getlist('line_require_sample[]')

    lines_data = []
    for idx, ver_id in enumerate(version_ids):
        if not ver_id or not ver_id.isdigit():
            continue
        version = BagDesignVersion.objects.select_related('design', 'design__product').filter(id=int(ver_id), is_active=True).first()
        if not version:
            continue
        try:
            qty = Decimal(quantities[idx] if idx < len(quantities) and quantities[idx] else '0')
            price = Decimal(unit_prices[idx] if idx < len(unit_prices) and unit_prices[idx] else '0')
            disc = Decimal(discounts[idx] if idx < len(discounts) and discounts[idx] else '0')
            tax_pct = Decimal(tax_percents[idx] if idx < len(tax_percents) and tax_percents[idx] else '0')
        except (InvalidOperation, ValueError):
            continue

        if qty <= 0:
            continue

        req_sample_val = sample_reqs[idx] if idx < len(sample_reqs) else 'YES'
        lines_data.append({
            'product': version.design.product,
            'bag_design': version.design,
            'design_version': version,
            'quantity': qty,
            'unit_price': max(price, Decimal('0.00')),
            'discount': max(disc, Decimal('0.00')),
            'tax_percent': max(tax_pct, Decimal('0.00')),
            'color': colors[idx].strip() if idx < len(colors) else '',
            'size': sizes[idx].strip() if idx < len(sizes) else '',
            'delivery_date': _parse_date(deliveries[idx] if idx < len(deliveries) else ''),
            'require_sample_approval': (req_sample_val == 'YES'),
        })
    return lines_data


@erp_access_required()
def dashboard_view(request):
    total_customers = Customer.objects.filter(is_active=True).count()
    open_leads = Lead.objects.filter(is_active=True).exclude(status__in=('CONVERTED', 'LOST')).count()
    active_designs = BagDesign.objects.filter(is_active=True).count()
    pending_samples = SampleRequest.objects.exclude(status__in=('APPROVED', 'REJECTED')).count()
    active_orders = SalesOrder.objects.exclude(status__in=('COMPLETED', 'CANCELLED')).count()
    total_order_value = SalesOrder.objects.exclude(status='CANCELLED').aggregate(total=Sum('grand_total'))['total'] or Decimal('0.00')

    recent_orders = SalesOrder.objects.select_related('customer', 'currency').prefetch_related('lines').all()[:10]
    pending_sample_list = SampleRequest.objects.select_related('bag_design', 'design_version', 'sales_order').exclude(
        status__in=('APPROVED', 'REJECTED')
    )[:8]

    return render(request, 'sales/dashboard.html', {
        'active_app': 'sales',
        'active_tab': 'dashboard',
        'total_customers': total_customers,
        'open_leads': open_leads,
        'active_designs': active_designs,
        'pending_samples': pending_samples,
        'active_orders': active_orders,
        'total_order_value': total_order_value,
        'recent_orders': recent_orders,
        'pending_sample_list': pending_sample_list,
    })


@erp_access_required()
def customers_leads_view(request):
    active_ui_tab = request.GET.get('tab', 'customers')

    # --- EXCEL EXPORT & SAMPLE TEMPLATE DOWNLOADS (GET) ---
    export_type = request.GET.get('export', '').strip()
    if export_type == 'customers':
        headers = ['Reference ID', 'Name', 'Company Name', 'Phone', 'Email', 'Country Code', 'Currency Code', 'Tax ID', 'Address', 'Status']
        rows = [
            [
                c.reference_id, c.name, c.company_name, c.phone, c.email,
                c.country.code if c.country else '',
                c.currency.code if c.currency else '',
                c.tax_id, c.address,
                'Active' if c.is_active else 'Archived'
            ]
            for c in Customer.objects.select_related('country', 'currency').all()
        ]
        return export_queryset_to_excel_csv('BSK_Customers', headers, rows)

    elif export_type == 'customers_template':
        headers = ['name', 'company_name', 'phone', 'email', 'country_code', 'currency_code', 'tax_id', 'address']
        rows = [['Global Bags Buyer', 'Global Retail Ltd', '+1-555-0199', 'buyer@globalretail.com', 'US', 'USD', 'TAX-9981', 'New York, USA']]
        return export_queryset_to_excel_csv('Customers_Import_Template', headers, rows)

    elif export_type == 'leads':
        headers = ['Reference ID', 'Name', 'Company Name', 'Phone', 'Email', 'Country Code', 'Source', 'Target Bag Types', 'Est Qty', 'Est Value', 'Followup Date', 'Stage', 'Lost Reason', 'Notes']
        rows = [
            [
                l.reference_id, l.name, l.company_name, l.phone, l.email,
                l.country.code if l.country else '',
                l.source, l.target_bag_types, l.estimated_quantity, l.estimated_value,
                l.next_followup_date.strftime('%Y-%m-%d') if l.next_followup_date else '',
                l.get_status_display(), l.lost_reason, l.notes
            ]
            for l in Lead.objects.select_related('country').all()
        ]
        return export_queryset_to_excel_csv('BSK_Sales_Leads', headers, rows)

    elif export_type == 'leads_template':
        headers = ['name', 'company_name', 'phone', 'email', 'country_code', 'source', 'target_bag_types', 'estimated_quantity', 'estimated_value', 'next_followup_date', 'notes']
        rows = [['Sarah Jenkins', 'EuroTrek Gear', '+49-170-123456', 'sarah@eurotrek.de', 'DE', 'Trade Fair', 'Laptop Backpack, Travel Duffel', '3000', '18500.00', '2026-12-15', 'Needs 1680D waterproof sample']]
        return export_queryset_to_excel_csv('Leads_Import_Template', headers, rows)

    # --- POST ACTIONS ---
    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        # 1. IMPORT CUSTOMERS FROM EXCEL/CSV
        if form_type == 'import_customers':
            rows = parse_uploaded_excel_csv(request.FILES.get('excel_file'))
            created_count = 0
            with transaction.atomic():
                for r in rows:
                    c_name = r.get('name', '').strip()
                    if not c_name:
                        continue
                    c_code = r.get('country_code', '').upper()
                    cur_code = r.get('currency_code', '').upper()
                    country = Country.objects.filter(code__iexact=c_code).first() if c_code else None
                    currency = Currency.objects.filter(code__iexact=cur_code).first() if cur_code else None
                    Customer.objects.create(
                        name=c_name,
                        company_name=r.get('company_name', ''),
                        phone=r.get('phone', ''),
                        email=r.get('email', ''),
                        country=country,
                        currency=currency,
                        tax_id=r.get('tax_id', ''),
                        address=r.get('address', ''),
                    )
                    created_count += 1
            messages.success(request, f"Successfully imported {created_count} customer(s) from Excel/CSV.")
            return redirect('/sales/customers-leads/?tab=customers')

        # 2. IMPORT LEADS FROM EXCEL/CSV
        elif form_type == 'import_leads':
            rows = parse_uploaded_excel_csv(request.FILES.get('excel_file'))
            created_count = 0
            with transaction.atomic():
                for r in rows:
                    l_name = r.get('name', '').strip()
                    if not l_name:
                        continue
                    c_code = r.get('country_code', '').upper()
                    country = Country.objects.filter(code__iexact=c_code).first() if c_code else None
                    try:
                        est_qty = Decimal(r.get('estimated_quantity') or '0')
                        est_val = Decimal(r.get('estimated_value') or '0')
                    except (InvalidOperation, ValueError):
                        est_qty = Decimal('0')
                        est_val = Decimal('0')
                    Lead.objects.create(
                        name=l_name,
                        company_name=r.get('company_name', ''),
                        phone=r.get('phone', ''),
                        email=r.get('email', ''),
                        country=country,
                        source=r.get('source', ''),
                        target_bag_types=r.get('target_bag_types', ''),
                        estimated_quantity=est_qty,
                        estimated_value=est_val,
                        next_followup_date=_parse_date(r.get('next_followup_date', '')),
                        notes=r.get('notes', ''),
                    )
                    created_count += 1
            messages.success(request, f"Successfully imported {created_count} lead(s) from Excel/CSV.")
            return redirect('/sales/customers-leads/?tab=leads')

        # 3. ADD / EDIT CUSTOMER (ALSO HANDLES 1-CLICK LEAD CONVERSION)
        elif form_type in ('add_customer', 'edit_customer'):
            cus_id = request.POST.get('cus_id', '').strip()
            convert_lead_id = request.POST.get('convert_lead_id', '').strip()
            name = request.POST.get('cus_name', '').strip()
            company_name = request.POST.get('cus_company', '').strip()
            email = request.POST.get('cus_email', '').strip()
            phone = request.POST.get('cus_phone', '').strip()
            country_id = request.POST.get('cus_country_id', '').strip()
            currency_id = request.POST.get('cus_currency_id', '').strip()
            tax_id = request.POST.get('cus_tax_id', '').strip()
            address = request.POST.get('cus_address', '').strip()
            img_file = request.FILES.get('cus_image')

            img_err = validate_uploaded_file(img_file, ALLOWED_IMAGE_EXTENSIONS)
            if img_err:
                messages.error(request, img_err)
                return redirect('/sales/customers-leads/?tab=customers')

            country = Country.objects.filter(id=int(country_id), is_active=True).first() if country_id.isdigit() else None
            currency = Currency.objects.filter(id=int(currency_id), is_active=True).first() if currency_id.isdigit() else None

            if not name:
                messages.error(request, 'Customer name is required.')
                return redirect('/sales/customers-leads/?tab=customers')

            with transaction.atomic():
                if form_type == 'edit_customer' and cus_id.isdigit():
                    cus = get_object_or_404(Customer, id=int(cus_id))
                    cus.name = name
                    cus.company_name = company_name
                    cus.email = email
                    cus.phone = phone
                    cus.country = country
                    cus.currency = currency
                    cus.tax_id = tax_id
                    cus.address = address
                    if img_file:
                        cus.image = img_file
                    cus.save()
                    log_audit(request.user, 'UPDATE', 'Customer', cus.id, str(cus))
                    messages.success(request, f"Customer '{cus.reference_id}' updated successfully.")
                else:
                    cus = Customer.objects.create(
                        name=name, company_name=company_name, email=email,
                        phone=phone, country=country, currency=currency,
                        tax_id=tax_id, address=address, image=img_file
                    )
                    log_audit(request.user, 'CREATE', 'Customer', cus.id, str(cus))

                    # If converted from a Lead, mark Lead as CONVERTED
                    if convert_lead_id.isdigit():
                        lead = Lead.objects.filter(id=int(convert_lead_id)).first()
                        if lead:
                            lead.status = 'CONVERTED'
                            lead.save(update_fields=['status'])
                            log_audit(request.user, 'CONVERT', 'Lead', lead.id, f"{lead.reference_id} -> {cus.reference_id}")
                            messages.success(request, f"Lead '{lead.reference_id}' converted to Customer '{cus.reference_id}'!")
                            return redirect('/sales/customers-leads/?tab=customers')

                    messages.success(request, f"Customer '{cus.reference_id} - {cus.name}' created successfully.")
            return redirect('/sales/customers-leads/?tab=customers')

        elif form_type in ('archive_customer', 'unarchive_customer'):
            cus_id = request.POST.get('cus_id', '').strip()
            if cus_id.isdigit():
                cus = get_object_or_404(Customer, id=int(cus_id))
                cus.is_active = (form_type == 'unarchive_customer')
                cus.save(update_fields=['is_active', 'updated_at'])
                log_audit(request.user, 'RESTORE' if cus.is_active else 'ARCHIVE', 'Customer', cus.id, str(cus))
                if cus.is_active:
                    messages.success(request, f"Customer '{cus.reference_id}' restored to Active.")
                else:
                    messages.warning(request, f"Customer '{cus.reference_id}' archived.")
            return redirect('/sales/customers-leads/?tab=customers')

        # 4. CANCEL / LOST LEAD WITH REASON NOTE
        elif form_type == 'cancel_lead':
            lead_id = request.POST.get('cancel_lead_id', '').strip()
            reason = request.POST.get('lost_reason', '').strip()
            if lead_id.isdigit():
                if not reason:
                    messages.error(request, 'Please enter the cancellation / lost reason note.')
                    return redirect('/sales/customers-leads/?tab=leads')
                lead = get_object_or_404(Lead, id=int(lead_id))
                lead.status = 'LOST'
                lead.lost_reason = reason
                lead.save(update_fields=['status', 'lost_reason'])
                log_audit(request.user, 'CANCEL_LEAD', 'Lead', lead.id, str(lead), {'lost_reason': reason})
                messages.warning(request, f"Lead '{lead.reference_id}' marked as Cancelled / Lost with reason recorded.")
            return redirect('/sales/customers-leads/?tab=leads')

        # 5. ADD / EDIT LEAD
        elif form_type in ('add_lead', 'edit_lead'):
            lead_id = request.POST.get('lead_id', '').strip()
            name = request.POST.get('lead_name', '').strip()
            company_name = request.POST.get('lead_company', '').strip()
            email = request.POST.get('lead_email', '').strip()
            phone = request.POST.get('lead_phone', '').strip()
            country_id = request.POST.get('lead_country_id', '').strip()
            source = request.POST.get('lead_source', '').strip()
            target_bag_types = request.POST.get('lead_bag_types', '').strip()
            est_qty_str = request.POST.get('lead_est_qty', '0').strip() or '0'
            est_val_str = request.POST.get('lead_est_val', '0').strip() or '0'
            followup_date = _parse_date(request.POST.get('lead_followup_date'))
            status = request.POST.get('lead_status', 'NEW').strip()
            notes = request.POST.get('lead_notes', '').strip()
            lost_reason = request.POST.get('lead_lost_reason', '').strip()

            country = Country.objects.filter(id=int(country_id), is_active=True).first() if country_id.isdigit() else None
            valid_statuses = {k for k, _ in Lead.STATUS_CHOICES}
            if status not in valid_statuses:
                status = 'NEW'

            try:
                est_qty = Decimal(est_qty_str)
                est_val = Decimal(est_val_str)
            except (InvalidOperation, ValueError):
                est_qty = Decimal('0.00')
                est_val = Decimal('0.00')

            if not name:
                messages.error(request, 'Lead contact name is required.')
                return redirect('/sales/customers-leads/?tab=leads')

            with transaction.atomic():
                if form_type == 'edit_lead' and lead_id.isdigit():
                    lead = get_object_or_404(Lead, id=int(lead_id))
                    lead.name = name
                    lead.company_name = company_name
                    lead.email = email
                    lead.phone = phone
                    lead.country = country
                    lead.source = source
                    lead.target_bag_types = target_bag_types
                    lead.estimated_quantity = max(est_qty, Decimal('0.00'))
                    lead.estimated_value = max(est_val, Decimal('0.00'))
                    lead.next_followup_date = followup_date
                    lead.status = status
                    lead.notes = notes
                    lead.lost_reason = lost_reason
                    lead.save()
                    log_audit(request.user, 'UPDATE', 'Lead', lead.id, str(lead))
                    messages.success(request, f"Lead '{lead.reference_id}' updated successfully.")
                else:
                    lead = Lead.objects.create(
                        name=name, company_name=company_name, email=email,
                        phone=phone, country=country, source=source,
                        target_bag_types=target_bag_types,
                        estimated_quantity=max(est_qty, Decimal('0.00')),
                        estimated_value=max(est_val, Decimal('0.00')),
                        next_followup_date=followup_date,
                        status=status, notes=notes, lost_reason=lost_reason
                    )
                    log_audit(request.user, 'CREATE', 'Lead', lead.id, str(lead))
                    messages.success(request, f"Lead '{lead.reference_id} - {lead.name}' created successfully.")
            return redirect('/sales/customers-leads/?tab=leads')

        elif form_type in ('archive_lead', 'unarchive_lead'):
            lead_id = request.POST.get('lead_id', '').strip()
            if lead_id.isdigit():
                lead = get_object_or_404(Lead, id=int(lead_id))
                lead.is_active = (form_type == 'unarchive_lead')
                lead.save(update_fields=['is_active'])
                log_audit(request.user, 'RESTORE' if lead.is_active else 'ARCHIVE', 'Lead', lead.id, str(lead))
                if lead.is_active:
                    messages.success(request, f"Lead '{lead.reference_id}' restored to Active.")
                else:
                    messages.warning(request, f"Lead '{lead.reference_id}' archived.")
            return redirect('/sales/customers-leads/?tab=leads')

    customers = Customer.objects.select_related('country', 'currency').all()
    leads = Lead.objects.select_related('country').all()

    return render(request, 'sales/customers_leads.html', {
        'active_app': 'sales',
        'active_tab': 'customers_leads',
        'active_ui_tab': active_ui_tab,
        'customers': customers,
        'leads': leads,
        'lead_statuses': Lead.STATUS_CHOICES,
    })


@erp_access_required()
def quotations_view(request):
    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'add_quotation':
            customer_id = request.POST.get('customer_id', '').strip()
            currency_id = request.POST.get('currency_id', '').strip()
            qtn_date = _parse_date(request.POST.get('quotation_date'), date.today())
            valid_until = _parse_date(request.POST.get('valid_until'))
            notes = request.POST.get('notes', '').strip()

            customer = Customer.objects.filter(id=int(customer_id), is_active=True).first() if customer_id.isdigit() else None
            currency = Currency.objects.filter(id=int(currency_id), is_active=True).first() if currency_id.isdigit() else None
            lines_data = _extract_order_lines_from_post(request)

            if not customer or not currency or not lines_data:
                messages.error(request, 'Customer, Currency, and at least one Bag Design line with quantity > 0 are required.')
                return redirect('sales:quotations')

            with transaction.atomic():
                qtn = Quotation.objects.create(
                    customer=customer, quotation_date=qtn_date, valid_until=valid_until,
                    currency=currency, status='SENT', notes=notes, created_by=request.user,
                )
                subtotal = Decimal('0.00')
                discount_total = Decimal('0.00')
                tax_total = Decimal('0.00')
                grand_total = Decimal('0.00')

                for l in lines_data:
                    fin = calculate_line_financials(l['quantity'], l['unit_price'], l['discount'], l['tax_percent'])
                    QuotationLine.objects.create(
                        quotation=qtn, product=l['product'], bag_design=l['bag_design'],
                        design_version=l['design_version'], quantity=l['quantity'],
                        unit_price=l['unit_price'], discount=fin['discount'],
                        tax_percent=l['tax_percent'], line_total=fin['line_total'],
                        color=l['color'], size=l['size'], delivery_date=l['delivery_date'],
                    )
                    subtotal += fin['gross']
                    discount_total += fin['discount']
                    tax_total += fin['tax_amount']
                    grand_total += fin['line_total']

                qtn.subtotal = subtotal
                qtn.discount_total = discount_total
                qtn.tax_total = tax_total
                qtn.grand_total = grand_total
                qtn.save(update_fields=['subtotal', 'discount_total', 'tax_total', 'grand_total'])
                log_audit(request.user, 'CREATE', 'Quotation', qtn.id, qtn.reference_id)
            messages.success(request, f"Quotation '{qtn.reference_id}' created with {len(lines_data)} design line(s).")
            return redirect('sales:quotations')

        elif form_type == 'convert_to_order':
            qtn_id = request.POST.get('qtn_id', '').strip()
            if qtn_id.isdigit():
                qtn = get_object_or_404(Quotation, id=int(qtn_id))
                q_lines = list(qtn.lines.select_related('product', 'bag_design', 'design_version'))
                if not q_lines:
                    messages.error(request, 'Quotation has no line items.')
                    return redirect('sales:quotations')

                gs = GlobalSetting.objects.first()
                default_sample = gs.require_sample_approval_default if gs else True

                lines_payload = [{
                    'product': ql.product, 'bag_design': ql.bag_design,
                    'design_version': ql.design_version, 'quantity': ql.quantity,
                    'unit_price': ql.unit_price, 'discount': ql.discount,
                    'tax_percent': ql.tax_percent, 'color': ql.color,
                    'size': ql.size, 'delivery_date': ql.delivery_date,
                    'require_sample_approval': default_sample,
                } for ql in q_lines]

                with transaction.atomic():
                    order = create_multi_design_sales_order(
                        customer=qtn.customer,
                        order_data={
                            'order_date': date.today(),
                            'expected_delivery_date': qtn.valid_until,
                            'currency': qtn.currency,
                            'notes': f"Converted from {qtn.reference_id}. {qtn.notes}".strip(),
                        },
                        lines_data=lines_payload,
                        user=request.user,
                    )
                    order.quotation = qtn
                    order.save(update_fields=['quotation'])
                    qtn.status = 'ACCEPTED'
                    qtn.save(update_fields=['status'])
                messages.success(request, f"Quotation '{qtn.reference_id}' converted to Sales Order '{order.reference_id}'!")
                return redirect('sales:sales_orders_delivery')

    quotations = Quotation.objects.select_related('customer', 'currency').prefetch_related('lines', 'lines__design_version').all()
    return render(request, 'sales/quotations.html', {
        'active_app': 'sales',
        'active_tab': 'quotations',
        'quotations': quotations,
        'today_str': date.today().strftime('%Y-%m-%d'),
    })


@erp_access_required()
def sales_orders_delivery_view(request):
    active_ui_tab = request.GET.get('tab', 'orders')

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'add_sales_order':
            customer_id = request.POST.get('customer_id', '').strip()
            currency_id = request.POST.get('currency_id', '').strip()
            order_date = _parse_date(request.POST.get('order_date'), date.today())
            expected_delivery = _parse_date(request.POST.get('expected_delivery_date'))
            payment_terms = request.POST.get('payment_terms', '').strip()
            shipping_dest = request.POST.get('shipping_destination', '').strip()
            notes = request.POST.get('notes', '').strip()

            customer = Customer.objects.filter(id=int(customer_id), is_active=True).first() if customer_id.isdigit() else None
            currency = Currency.objects.filter(id=int(currency_id), is_active=True).first() if currency_id.isdigit() else None
            lines_data = _extract_order_lines_from_post(request)

            if not customer or not currency or not lines_data:
                messages.error(request, 'Customer, Currency, and at least one Bag Design line with quantity > 0 are required.')
                return redirect('/sales/sales-orders/?tab=orders')

            try:
                order = create_multi_design_sales_order(
                    customer=customer,
                    order_data={
                        'order_date': order_date, 'expected_delivery_date': expected_delivery,
                        'payment_terms': payment_terms, 'currency': currency,
                        'shipping_destination': shipping_dest, 'notes': notes,
                    },
                    lines_data=lines_data,
                    user=request.user,
                )
                messages.success(request, f"Sales Order '{order.reference_id}' created with {len(lines_data)} bag design(s).")
            except ValidationError as e:
                messages.error(request, str(e))
            return redirect('/sales/sales-orders/?tab=orders')

        elif form_type == 'confirm_order':
            order_id = request.POST.get('order_id', '').strip()
            if order_id.isdigit():
                order = get_object_or_404(SalesOrder, id=int(order_id))
                try:
                    confirm_sales_order(sales_order=order, user=request.user)
                    messages.success(request, f"Sales Order '{order.reference_id}' CONFIRMED and Design Snapshots locked!")
                except ValidationError as e:
                    messages.error(request, str(e))
            return redirect('/sales/sales-orders/?tab=orders')

        elif form_type == 'create_line_sample':
            line_id = request.POST.get('so_line_id', '').strip()
            if line_id.isdigit():
                line = get_object_or_404(SalesOrderLine, id=int(line_id))
                with transaction.atomic():
                    smp = SampleRequest.objects.create(
                        sales_order=line.sales_order, sales_order_line=line,
                        bag_design=line.bag_design, design_version=line.design_version,
                        sample_quantity=1, sample_date=date.today(),
                        status='SAMPLE_PRODUCTION',
                        notes=f"Pre-production sample for {line.sales_order.reference_id}",
                        created_by=request.user,
                    )
                    log_audit(request.user, 'CREATE', 'SampleRequest', smp.id, smp.reference_id)
                messages.success(request, f"Sample Request '{smp.reference_id}' created for {line.design_version.version_code}.")
            return redirect('/sales/sales-orders/?tab=orders')

        elif form_type == 'add_delivery_plan':
            line_id = request.POST.get('dp_line_id', '').strip()
            planned_date = _parse_date(request.POST.get('planned_date'), date.today())
            qty_str = request.POST.get('planned_quantity', '0').strip() or '0'
            notes = request.POST.get('dp_notes', '').strip()

            line = SalesOrderLine.objects.select_related('sales_order').filter(id=int(line_id)).first() if line_id.isdigit() else None
            try:
                qty = Decimal(qty_str)
            except (InvalidOperation, ValueError):
                qty = Decimal('0')

            if not line or qty <= 0:
                messages.error(request, 'Select a valid Order Line and positive delivery quantity.')
                return redirect('/sales/sales-orders/?tab=delivery')

            with transaction.atomic():
                dp = DeliveryPlan.objects.create(
                    sales_order=line.sales_order, sales_order_line=line,
                    planned_date=planned_date, planned_quantity=qty, notes=notes,
                )
                log_audit(request.user, 'CREATE', 'DeliveryPlan', dp.id, str(dp))
            messages.success(request, f"Delivery schedule added for {line.sales_order.reference_id} ({qty} pcs).")
            return redirect('/sales/sales-orders/?tab=delivery')

    orders = SalesOrder.objects.select_related('customer', 'currency').prefetch_related(
        'lines', 'lines__product', 'lines__bag_design', 'lines__design_version'
    ).all()
    order_lines = SalesOrderLine.objects.select_related(
        'sales_order', 'sales_order__customer', 'product', 'design_version'
    ).exclude(sales_order__status='CANCELLED').order_by('-id')
    delivery_plans = DeliveryPlan.objects.select_related(
        'sales_order', 'sales_order__customer', 'sales_order_line', 'sales_order_line__design_version'
    ).all()

    return render(request, 'sales/sales_orders_delivery.html', {
        'active_app': 'sales',
        'active_tab': 'sales_orders_delivery',
        'active_ui_tab': active_ui_tab,
        'orders': orders,
        'order_lines': order_lines,
        'delivery_plans': delivery_plans,
        'today_str': date.today().strftime('%Y-%m-%d'),
    })


@erp_access_required()
def designs_samples_view(request):
    active_ui_tab = request.GET.get('tab', 'designs')

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'add_design':
            name = request.POST.get('design_name', '').strip()
            product_id = request.POST.get('product_id', '').strip()
            notes = request.POST.get('design_notes', '').strip()
            att_type = request.POST.get('att_type', 'FRONT_VIEW').strip()
            att_file = request.FILES.get('att_file')

            product = Product.objects.filter(id=int(product_id), is_active=True).first() if product_id.isdigit() else None
            if not name or not product:
                messages.error(request, 'Design Name and Bag Product Type are required.')
                return redirect('/sales/designs-samples/?tab=designs')

            file_err = validate_uploaded_file(att_file, ALLOWED_ATTACHMENT_EXTENSIONS)
            if file_err:
                messages.error(request, file_err)
                return redirect('/sales/designs-samples/?tab=designs')

            spec_data = {
                'dimensions': request.POST.get('dimensions', '').strip(),
                'fabric_type': request.POST.get('fabric_type', '').strip(),
                'color_specification': request.POST.get('color_specification', '').strip(),
                'zipper_specification': request.POST.get('zipper_specification', '').strip(),
                'logo_branding': request.POST.get('logo_branding', '').strip(),
                'pocket_details': request.POST.get('pocket_details', '').strip(),
                'stitching_requirements': request.POST.get('stitching_requirements', '').strip(),
                'accessories': request.POST.get('accessories', '').strip(),
                'packaging_instructions': request.POST.get('packaging_instructions', '').strip(),
                'material_specification': request.POST.get('material_specification', '').strip(),
                'design_notes': notes,
            }

            with transaction.atomic():
                design = BagDesign.objects.create(name=name, product=product, notes=notes)
                version = create_design_version(
                    design=design, spec_data=spec_data,
                    change_note='Initial Design Version (V01)', status='APPROVED', user=request.user,
                )
                if att_file:
                    DesignAttachment.objects.create(
                        design_version=version, attachment_type=att_type,
                        file=att_file, file_name=att_file.name, uploaded_by=request.user,
                    )
                log_audit(request.user, 'CREATE', 'BagDesign', design.id, str(design))
            messages.success(request, f"Bag Design '{design.reference_id}' ({version.version_code}) created successfully.")
            return redirect('/sales/designs-samples/?tab=designs')

        elif form_type == 'add_version':
            design_id = request.POST.get('ver_design_id', '').strip()
            change_note = request.POST.get('change_note', '').strip()
            att_type = request.POST.get('ver_att_type', 'FRONT_VIEW').strip()
            att_file = request.FILES.get('ver_att_file')

            design = BagDesign.objects.filter(id=int(design_id), is_active=True).first() if design_id.isdigit() else None
            if not design:
                messages.error(request, 'Please select a valid Bag Design.')
                return redirect('/sales/designs-samples/?tab=designs')

            file_err = validate_uploaded_file(att_file, ALLOWED_ATTACHMENT_EXTENSIONS)
            if file_err:
                messages.error(request, file_err)
                return redirect('/sales/designs-samples/?tab=designs')

            spec_data = {
                'dimensions': request.POST.get('ver_dimensions', '').strip(),
                'fabric_type': request.POST.get('ver_fabric_type', '').strip(),
                'color_specification': request.POST.get('ver_color_specification', '').strip(),
                'zipper_specification': request.POST.get('ver_zipper_specification', '').strip(),
                'logo_branding': request.POST.get('ver_logo_branding', '').strip(),
                'pocket_details': request.POST.get('ver_pocket_details', '').strip(),
                'stitching_requirements': request.POST.get('ver_stitching_requirements', '').strip(),
                'accessories': request.POST.get('ver_accessories', '').strip(),
                'packaging_instructions': request.POST.get('ver_packaging_instructions', '').strip(),
                'material_specification': request.POST.get('ver_material_specification', '').strip(),
                'design_notes': change_note,
            }

            with transaction.atomic():
                version = create_design_version(
                    design=design, spec_data=spec_data,
                    change_note=change_note or 'New design revision', status='APPROVED', user=request.user,
                )
                if att_file:
                    DesignAttachment.objects.create(
                        design_version=version, attachment_type=att_type,
                        file=att_file, file_name=att_file.name, uploaded_by=request.user,
                    )
            messages.success(request, f"New version '{version.version_code}' created successfully.")
            return redirect('/sales/designs-samples/?tab=designs')

        elif form_type == 'add_attachment':
            ver_id = request.POST.get('att_version_id', '').strip()
            att_type = request.POST.get('att_only_type', 'TECHNICAL_DRAWING').strip()
            att_file = request.FILES.get('att_only_file')

            version = BagDesignVersion.objects.filter(id=int(ver_id), is_active=True).first() if ver_id.isdigit() else None
            if not version or not att_file:
                messages.error(request, 'Design Version and File are required.')
                return redirect('/sales/designs-samples/?tab=designs')

            file_err = validate_uploaded_file(att_file, ALLOWED_ATTACHMENT_EXTENSIONS)
            if file_err:
                messages.error(request, file_err)
                return redirect('/sales/designs-samples/?tab=designs')

            with transaction.atomic():
                att = DesignAttachment.objects.create(
                    design_version=version, attachment_type=att_type,
                    file=att_file, file_name=att_file.name, uploaded_by=request.user,
                )
                log_audit(request.user, 'CREATE', 'DesignAttachment', att.id, str(att))
            messages.success(request, f"Attachment uploaded to {version.version_code}.")
            return redirect('/sales/designs-samples/?tab=designs')

        elif form_type in ('archive_design', 'unarchive_design'):
            design_id = request.POST.get('design_id', '').strip()
            if design_id.isdigit():
                design = get_object_or_404(BagDesign, id=int(design_id))
                design.is_active = (form_type == 'unarchive_design')
                design.status = 'ACTIVE' if design.is_active else 'ARCHIVED'
                design.save(update_fields=['is_active', 'status', 'updated_at'])
                log_audit(request.user, 'RESTORE' if design.is_active else 'ARCHIVE', 'BagDesign', design.id, str(design))
                if design.is_active:
                    messages.success(request, f"Design '{design.reference_id}' restored.")
                else:
                    messages.warning(request, f"Design '{design.reference_id}' archived.")
            return redirect('/sales/designs-samples/?tab=designs')

        elif form_type == 'add_sample':
            ver_id = request.POST.get('smp_version_id', '').strip()
            qty_str = request.POST.get('smp_quantity', '1').strip() or '1'
            cost_str = request.POST.get('smp_cost', '0').strip() or '0'
            smp_date = _parse_date(request.POST.get('smp_date'), date.today())
            notes = request.POST.get('smp_notes', '').strip()

            version = BagDesignVersion.objects.select_related('design').filter(id=int(ver_id), is_active=True).first() if ver_id.isdigit() else None
            if not version:
                messages.error(request, 'Please select a valid Design Version.')
                return redirect('/sales/designs-samples/?tab=samples')

            try:
                smp_qty = max(int(qty_str), 1)
                smp_cost = max(Decimal(cost_str), Decimal('0.00'))
            except (ValueError, InvalidOperation):
                smp_qty = 1
                smp_cost = Decimal('0.00')

            with transaction.atomic():
                smp = SampleRequest.objects.create(
                    bag_design=version.design, design_version=version,
                    sample_quantity=smp_qty, sample_cost=smp_cost,
                    sample_date=smp_date, status='SAMPLE_PRODUCTION',
                    notes=notes, created_by=request.user,
                )
                log_audit(request.user, 'CREATE', 'SampleRequest', smp.id, smp.reference_id)
            messages.success(request, f"Sample Request '{smp.reference_id}' created for {version.version_code}.")
            return redirect('/sales/designs-samples/?tab=samples')

        elif form_type == 'sample_decision':
            smp_id = request.POST.get('smp_id', '').strip()
            decision = request.POST.get('decision', '').strip()
            note = request.POST.get('approval_note', '').strip()

            if smp_id.isdigit() and decision in ('APPROVED', 'REJECTED'):
                smp = get_object_or_404(SampleRequest, id=int(smp_id))
                try:
                    approve_sample_request(
                        sample_request=smp, approval_status=decision,
                        approval_note=note, user=request.user,
                    )
                    if decision == 'APPROVED':
                        messages.success(request, f"Sample '{smp.reference_id}' marked as APPROVED by Client.")
                    else:
                        messages.warning(request, f"Sample '{smp.reference_id}' marked as REJECTED.")
                except ValidationError as e:
                    messages.error(request, str(e))
            return redirect('/sales/designs-samples/?tab=samples')

    designs = BagDesign.objects.select_related('product').prefetch_related(
        'versions', 'versions__specification', 'versions__attachments'
    ).all()
    samples = SampleRequest.objects.select_related(
        'bag_design', 'design_version', 'sales_order', 'approval'
    ).all()

    return render(request, 'sales/designs_samples.html', {
        'active_app': 'sales',
        'active_tab': 'designs_samples',
        'active_ui_tab': active_ui_tab,
        'designs': designs,
        'samples': samples,
        'attachment_types': DesignAttachment.ATTACHMENT_TYPES,
        'today_str': date.today().strftime('%Y-%m-%d'),
    })