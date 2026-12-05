import json
from datetime import date
from decimal import Decimal, InvalidOperation
from django.shortcuts import get_object_or_404, render, redirect
from django.http import HttpResponse
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.html import format_html, format_html_join
from django.views.decorators.http import require_POST
from django.contrib.auth import authenticate, login, logout
from django.contrib import messages
from django.db import transaction
from django.db.models import Q, Sum
from .models import (
    Company, GlobalSetting, IDSequence, AuditLog, Country, Currency,
    SystemMailSettings, SubscriptionBillingConfig, BillingNotice, BillingTransaction,
)
from .permissions import (
    erp_access_required,
    get_or_create_user_profile,
    get_user_allowed_apps,
    is_super_admin_user,
)
from .services import generate_reference_id, log_audit
from .excel_utils import export_queryset_to_excel_csv
from inventory.models import Category, Unit, Warehouse, InternalLocation, Product, RawMaterial, Stock
from sales.models import Customer, BagDesign, BagDesignVersion, SalesOrder, Lead
from procurement.models import Supplier, MaterialRequisition, PurchaseOrder, RequestForQuotation
from manufacturing.models import BillOfMaterials, ProductionOrder, FloorMaterialRequest
from import_shipment.models import CommercialInvoice, ShipmentDispatch


def get_client_ip(request):
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def login_view(request):
    if request.user.is_authenticated:
        return redirect('core:dashboard_placeholder')

    context = {'username': '', 'field_errors': {}, 'error_message': ''}

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        context['username'] = username

        field_errors = {}
        if not username:
            field_errors['username'] = 'Username is required.'
        if not password:
            field_errors['password'] = 'Password is required.'

        if field_errors:
            context['field_errors'] = field_errors
            return render(request, 'core/login.html', context)

        user = authenticate(request, username=username, password=password)
        if user is not None:
            if user.is_active:
                login(request, user)
                log_audit(
                    user=user,
                    action='LOGIN',
                    model_name='User',
                    object_id=user.id,
                    object_repr=user.username,
                    ip_address=get_client_ip(request),
                )
                messages.success(request, f"Welcome back, {user.username}!")
                return redirect('core:dashboard_placeholder')
            else:
                context['error_message'] = 'This account is inactive.'
        else:
            context['error_message'] = 'Invalid username or password.'

    return render(request, 'core/login.html', context)


def logout_view(request):
    if request.method == 'POST' and request.user.is_authenticated:
        log_audit(
            user=request.user,
            action='LOGOUT',
            model_name='User',
            object_id=request.user.id,
            object_repr=request.user.username,
            ip_address=get_client_ip(request),
        )
        logout(request)
        messages.success(request, "You have been logged out successfully.")
    return redirect('core:login')


def _get_bdt_symbol():
    global_setting = GlobalSetting.objects.first()
    if global_setting and global_setting.currency:
        if global_setting.currency.code.upper() == 'BDT':
            return '৳'
        return global_setting.currency.symbol or '৳'
    if global_setting and global_setting.currency_symbol:
        return '৳' if global_setting.currency_symbol == '$' else global_setting.currency_symbol
    bdt = Currency.objects.filter(code__iexact='BDT').first()
    return bdt.symbol if (bdt and bdt.symbol) else '৳'


@erp_access_required()
def dashboard_placeholder_view(request):
    """
    Master Executive Dashboard: Real-time cross-app KPIs, Chart.js datasets, and factory alerts.
    """
    currency_symbol = _get_bdt_symbol()

    # 1. Sales & Export KPIs
    total_sales_revenue = SalesOrder.objects.exclude(status='CANCELLED').aggregate(
        total=Sum('grand_total')
    )['total'] or Decimal('0.00')
    active_sales_orders = SalesOrder.objects.exclude(status__in=('COMPLETED', 'CANCELLED')).count()
    open_leads = Lead.objects.filter(status__in=('NEW', 'QUALIFIED', 'SAMPLE_SENT')).count()

    total_export_invoiced = CommercialInvoice.objects.exclude(status='CANCELLED').aggregate(
        total=Sum('grand_total')
    )['total'] or Decimal('0.00')
    active_shipments = ShipmentDispatch.objects.exclude(status='DELIVERED').count()

    # 2. Manufacturing KPIs
    mfg_agg = ProductionOrder.objects.exclude(status='CANCELLED').aggregate(
        target=Sum('target_quantity'),
        completed=Sum('completed_quantity'),
        damaged=Sum('rejected_quantity'),
    )
    mfg_target = mfg_agg['target'] or Decimal('0.00')
    mfg_completed = mfg_agg['completed'] or Decimal('0.00')
    mfg_damaged = mfg_agg['damaged'] or Decimal('0.00')
    mfg_remaining = max(mfg_target - mfg_completed, Decimal('0.00'))
    active_work_orders = ProductionOrder.objects.exclude(status__in=('COMPLETED', 'CANCELLED')).count()
    pending_floor_approvals = FloorMaterialRequest.objects.filter(status='PENDING_ADMIN').count()

    # 3. Procurement KPIs
    total_po_spend = PurchaseOrder.objects.exclude(status='CANCELLED').aggregate(
        total=Sum('grand_total')
    )['total'] or Decimal('0.00')
    open_rfqs = RequestForQuotation.objects.filter(status='OPEN').count()
    open_pos = PurchaseOrder.objects.filter(status__in=('DRAFT', 'ISSUED', 'PARTIALLY_RECEIVED')).count()

    # 4. Inventory & Low-Stock Alerts
    fg_stock_qty = Stock.objects.filter(item_type='PRODUCT').aggregate(total=Sum('quantity'))['total'] or Decimal('0.000')
    rm_stock_qty = Stock.objects.filter(item_type='RAW_MATERIAL').aggregate(total=Sum('quantity'))['total'] or Decimal('0.000')

    low_stock_alerts = []
    for rm in RawMaterial.objects.select_related('unit', 'category').filter(is_active=True, reorder_level__gt=0):
        avail = Stock.objects.filter(raw_material=rm).aggregate(total=Sum('quantity'))['total'] or Decimal('0.000')
        if avail <= rm.reorder_level:
            low_stock_alerts.append({
                'material': rm,
                'available': avail,
                'reorder_level': rm.reorder_level,
                'shortage': max(rm.reorder_level - avail, Decimal('0.000')),
            })

    # 5. Chart 1: Monthly Sales Orders vs Purchase Spend (Last 6 Months)
    today = date.today()
    month_labels = []
    sales_series = []
    po_series = []

    for i in range(5, -1, -1):
        year = today.year
        month = today.month - i
        while month <= 0:
            month += 12
            year -= 1
        m_start = date(year, month, 1)
        if month == 12:
            m_end = date(year + 1, 1, 1)
        else:
            m_end = date(year, month + 1, 1)

        month_labels.append(m_start.strftime('%b %Y'))
        s_val = SalesOrder.objects.exclude(status='CANCELLED').filter(
            order_date__gte=m_start, order_date__lt=m_end
        ).aggregate(total=Sum('grand_total'))['total'] or Decimal('0.00')
        p_val = PurchaseOrder.objects.exclude(status='CANCELLED').filter(
            order_date__gte=m_start, order_date__lt=m_end
        ).aggregate(total=Sum('grand_total'))['total'] or Decimal('0.00')

        sales_series.append(float(s_val))
        po_series.append(float(p_val))

    # 6. Chart 2: Warehouse Stock Breakdown
    wh_labels = []
    wh_fg_data = []
    wh_rm_data = []
    for wh in Warehouse.objects.filter(is_active=True).order_by('reference_id'):
        wh_labels.append(f"{wh.reference_id} ({wh.name[:16]})")
        fg_w = Stock.objects.filter(warehouse=wh, item_type='PRODUCT').aggregate(t=Sum('quantity'))['t'] or Decimal('0')
        rm_w = Stock.objects.filter(warehouse=wh, item_type='RAW_MATERIAL').aggregate(t=Sum('quantity'))['t'] or Decimal('0')
        wh_fg_data.append(float(fg_w))
        wh_rm_data.append(float(rm_w))

    # 7. Recent Cross-App Activity Feed
    recent_audits = AuditLog.objects.select_related('user').all()[:8]

    chart_payload = {
        'months': month_labels,
        'sales_series': sales_series,
        'po_series': po_series,
        'mfg_breakdown': [float(mfg_completed), float(mfg_remaining), float(mfg_damaged)],
        'wh_labels': wh_labels or ['No Warehouse'],
        'wh_fg_data': wh_fg_data or [0],
        'wh_rm_data': wh_rm_data or [0],
    }

    return render(request, 'core/dashboard.html', {
        'active_app': 'dashboard',
        'active_tab': 'dashboard',
        'currency_symbol': currency_symbol,
        'total_sales_revenue': total_sales_revenue,
        'active_sales_orders': active_sales_orders,
        'open_leads': open_leads,
        'total_export_invoiced': total_export_invoiced,
        'active_shipments': active_shipments,
        'mfg_target': mfg_target,
        'mfg_completed': mfg_completed,
        'mfg_damaged': mfg_damaged,
        'active_work_orders': active_work_orders,
        'pending_floor_approvals': pending_floor_approvals,
        'total_po_spend': total_po_spend,
        'open_rfqs': open_rfqs,
        'open_pos': open_pos,
        'fg_stock_qty': fg_stock_qty,
        'rm_stock_qty': rm_stock_qty,
        'low_stock_alerts': low_stock_alerts[:6],
        'low_stock_count': len(low_stock_alerts),
        'recent_audits': recent_audits,
        'chart_payload_json': json.dumps(chart_payload),
    })


def render_dropdown_response(items):
    if not items:
        return HttpResponse(
            '<div class="smart-dropdown-empty">'
            '<i class="fa-solid fa-magnifying-glass"></i> No results found'
            '</div>'
        )

    rows = []
    for item in items:
        meta_html = (
            format_html('<span class="smart-dropdown-item-meta">{}</span>', item['meta'])
            if item.get('meta') else ''
        )
        rows.append((item['id'], item['display'], item['label'], meta_html))

    html = format_html_join(
        '',
        '<div class="smart-dropdown-item" data-id="{}" data-display="{}">'
        '<span class="smart-dropdown-item-main">{}</span>{}'
        '</div>',
        rows
    )
    return HttpResponse(html)


@erp_access_required()
def lookup_dropdown_view(request, model_type):
    m_type = (model_type or '').strip().lower()
    query = request.GET.get('q', '').strip()
    items = []

    allowed_apps = get_user_allowed_apps(request.user)
    if '*' not in allowed_apps:
        lookup_app_map = {
            'product_category': 'inventory',
            'raw_material_category': 'inventory',
            'warehouse': 'inventory',
            'internal_location': 'inventory',
            'product': 'inventory',
            'raw_material': 'inventory',
            'material_specialty': 'inventory',
            'customer': 'sales',
            'bag_design': 'sales',
            'design_version': 'sales',
            'sales_order': 'sales',
            'supplier': 'procurement',
            'material_requisition': 'procurement',
            'purchase_order': 'procurement',
            'bom': 'manufacturing',
            'commercial_invoice': 'import_shipment',
        }
        req_app = lookup_app_map.get(m_type)
        if req_app and req_app not in allowed_apps:
            return render_dropdown_response([])

    if m_type == 'country':
        qs = Country.objects.filter(is_active=True)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(code__icontains=query) | Q(phone_code__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': obj.name,
                'meta': f"{obj.code} {obj.phone_code}".strip(),
                'display': f"{obj.name} ({obj.code})",
            })

    elif m_type == 'currency':
        qs = Currency.objects.filter(is_active=True)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(code__icontains=query) | Q(symbol__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.code} - {obj.name}",
                'meta': obj.symbol,
                'display': f"{obj.code} - {obj.name} ({obj.symbol})",
            })

    elif m_type == 'product_category':
        qs = Category.objects.filter(is_active=True, category_type='PRODUCT')
        if query:
            qs = qs.filter(name__icontains=query)
        for obj in qs[:30]:
            items.append({'id': obj.id, 'label': obj.name, 'meta': 'Product', 'display': obj.name})

    elif m_type == 'raw_material_category':
        qs = Category.objects.filter(is_active=True, category_type='RAW_MATERIAL')
        if query:
            qs = qs.filter(name__icontains=query)
        for obj in qs[:30]:
            items.append({'id': obj.id, 'label': obj.name, 'meta': 'Raw Material', 'display': obj.name})

    elif m_type == 'unit':
        qs = Unit.objects.filter(is_active=True)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(short_code__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': obj.name,
                'meta': obj.short_code,
                'display': f"{obj.name} ({obj.short_code})",
            })

    elif m_type == 'warehouse':
        qs = Warehouse.objects.filter(is_active=True)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(reference_id__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': obj.name,
                'meta': obj.reference_id,
                'display': f"{obj.reference_id} - {obj.name}",
            })

    elif m_type == 'internal_location':
        qs = InternalLocation.objects.select_related('warehouse').filter(is_active=True, warehouse__is_active=True)
        if query:
            qs = qs.filter(
                Q(name__icontains=query) | Q(code__icontains=query) |
                Q(warehouse__name__icontains=query) | Q(warehouse__reference_id__icontains=query)
            )
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.code} - {obj.name}",
                'meta': obj.warehouse.reference_id,
                'display': f"{obj.warehouse.reference_id} / {obj.code} - {obj.name}",
            })

    elif m_type == 'product':
        qs = Product.objects.select_related('unit').filter(is_active=True)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(reference_id__icontains=query) | Q(external_code__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} - {obj.name}",
                'meta': obj.unit.short_code,
                'display': f"{obj.reference_id} - {obj.name}",
            })

    elif m_type == 'raw_material':
        qs = RawMaterial.objects.select_related('unit').filter(is_active=True)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(reference_id__icontains=query) | Q(external_code__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} - {obj.name}",
                'meta': obj.unit.short_code,
                'display': f"{obj.reference_id} - {obj.name}",
            })

    elif m_type == 'material_specialty':
        cat_qs = Category.objects.filter(is_active=True, category_type='RAW_MATERIAL')
        rm_qs = RawMaterial.objects.filter(is_active=True)
        if query:
            cat_qs = cat_qs.filter(name__icontains=query)
            rm_qs = rm_qs.filter(Q(name__icontains=query) | Q(specification__icontains=query))

        seen = set()
        for c in cat_qs[:15]:
            if c.name not in seen:
                seen.add(c.name)
                items.append({
                    'id': c.name,
                    'label': c.name,
                    'meta': 'Category',
                    'display': c.name,
                })
        for r in rm_qs[:20]:
            if r.name not in seen:
                seen.add(r.name)
                items.append({
                    'id': r.name,
                    'label': r.name,
                    'meta': r.reference_id,
                    'display': r.name,
                })

    elif m_type == 'customer':
        qs = Customer.objects.filter(is_active=True)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(company_name__icontains=query) | Q(reference_id__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} - {obj.name}",
                'meta': obj.company_name or 'Customer',
                'display': f"{obj.reference_id} - {obj.name}",
            })

    elif m_type == 'bag_design':
        qs = BagDesign.objects.select_related('product').filter(is_active=True)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(reference_id__icontains=query) | Q(product__name__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} - {obj.name}",
                'meta': obj.product.name,
                'display': f"{obj.reference_id} - {obj.name}",
            })

    elif m_type == 'design_version':
        qs = BagDesignVersion.objects.select_related('design', 'design__product').filter(is_active=True)
        if query:
            qs = qs.filter(
                Q(version_code__icontains=query) | Q(design__name__icontains=query) | Q(design__reference_id__icontains=query)
            )
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.version_code} - {obj.design.name}",
                'meta': obj.design.product.name,
                'display': f"{obj.version_code} - {obj.design.name}",
            })

    elif m_type == 'sales_order':
        qs = SalesOrder.objects.select_related('customer').exclude(status='CANCELLED')
        if query:
            qs = qs.filter(Q(reference_id__icontains=query) | Q(customer__name__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} - {obj.customer.name}",
                'meta': obj.status,
                'display': f"{obj.reference_id} - {obj.customer.name}",
            })

    elif m_type == 'supplier':
        qs = Supplier.objects.filter(is_active=True)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(reference_id__icontains=query) | Q(material_specialty__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} - {obj.name}",
                'meta': obj.get_supplier_type_display(),
                'display': f"{obj.reference_id} - {obj.name}",
            })

    elif m_type == 'material_requisition':
        qs = MaterialRequisition.objects.filter(status__in=('APPROVED', 'SUBMITTED'))
        if query:
            qs = qs.filter(Q(reference_id__icontains=query) | Q(department__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} ({obj.department})",
                'meta': obj.priority,
                'display': f"{obj.reference_id} - {obj.department}",
            })

    elif m_type == 'purchase_order':
        qs = PurchaseOrder.objects.select_related('supplier').filter(status__in=('ISSUED', 'PARTIALLY_RECEIVED'))
        if query:
            qs = qs.filter(Q(reference_id__icontains=query) | Q(supplier__name__icontains=query))
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} - {obj.supplier.name}",
                'meta': obj.status,
                'display': f"{obj.reference_id} - {obj.supplier.name}",
            })

    elif m_type == 'bom':
        qs = BillOfMaterials.objects.select_related('product', 'design_version').filter(is_active=True)
        if query:
            qs = qs.filter(
                Q(reference_id__icontains=query) | Q(name__icontains=query) |
                Q(design_version__version_code__icontains=query) | Q(product__name__icontains=query)
            )
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} - {obj.name}",
                'meta': obj.design_version.version_code,
                'display': f"{obj.reference_id} - {obj.name} ({obj.design_version.version_code})",
            })

    elif m_type == 'commercial_invoice':
        qs = CommercialInvoice.objects.select_related('customer', 'sales_order').exclude(status='CANCELLED')
        if query:
            qs = qs.filter(
                Q(reference_id__icontains=query) | Q(customer__name__icontains=query) |
                Q(sales_order__reference_id__icontains=query) | Q(lc_contract_no__icontains=query)
            )
        for obj in qs[:30]:
            items.append({
                'id': obj.id,
                'label': f"{obj.reference_id} - {obj.customer.name}",
                'meta': obj.sales_order.reference_id,
                'display': f"{obj.reference_id} - {obj.customer.name} ({obj.sales_order.reference_id})",
            })

    return render_dropdown_response(items)


@erp_access_required()
def settings_view(request):
    company = Company.objects.first()
    if not company:
        company = Company.objects.create(name="BSK Bag Manufacturing Ltd.")

    global_setting = GlobalSetting.objects.first()
    if not global_setting:
        bd = Country.objects.filter(code='BD').first()
        bdt = Currency.objects.filter(code='BDT').first()
        global_setting = GlobalSetting.objects.create(
            country=bd,
            currency=bdt,
            default_country=bd.name if bd else 'Bangladesh',
            default_currency=bdt.code if bdt else 'BDT',
            currency_symbol=bdt.symbol if bdt else '৳',
        )

    user_is_super_admin = is_super_admin_user(request.user)
    field_errors = {}
    active_ui_tab = request.GET.get('tab', 'general')

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'company':
            active_ui_tab = 'general'
            name = request.POST.get('name', '').strip()
            legal_name = request.POST.get('legal_name', '').strip()
            phone = request.POST.get('phone', '').strip()
            email = request.POST.get('email', '').strip()
            website = request.POST.get('website', '').strip()
            address = request.POST.get('address', '').strip()
            tax_id = request.POST.get('tax_id', '').strip()

            if not name:
                field_errors['name'] = 'Company name is required.'
            if email and '@' not in email:
                field_errors['email'] = 'Please enter a valid email address.'

            if not field_errors:
                with transaction.atomic():
                    company.name = name
                    company.legal_name = legal_name
                    company.phone = phone
                    company.email = email
                    company.website = website
                    company.address = address
                    company.tax_id = tax_id
                    company.save()

                    log_audit(
                        user=request.user,
                        action='UPDATE',
                        model_name='Company',
                        object_id=company.id,
                        object_repr=company.name,
                        changes={'name': name, 'email': email, 'phone': phone},
                        ip_address=get_client_ip(request),
                    )
                messages.success(request, "Company profile updated successfully.")
                return redirect('core:settings')

        elif form_type == 'global_setting':
            active_ui_tab = 'general'
            country_id = request.POST.get('country_id', '').strip()
            currency_id = request.POST.get('currency_id', '').strip()
            timezone_val = request.POST.get('timezone', '').strip()
            require_sample = request.POST.get('require_sample_approval_default') == 'on'

            # Only Super Admin can add or update Email & App Password
            sa_email = (request.POST.get('super_admin_email') or '').strip() if user_is_super_admin else ''
            sa_app_pass = (request.POST.get('super_admin_app_password') or '').strip() if user_is_super_admin else ''

            selected_country = None
            selected_currency = None

            if not country_id or not country_id.isdigit():
                field_errors['country_id'] = 'Please select a valid country from the dropdown.'
            else:
                selected_country = Country.objects.filter(id=int(country_id), is_active=True).first()
                if not selected_country:
                    field_errors['country_id'] = 'Selected country is invalid or inactive.'

            if not currency_id or not currency_id.isdigit():
                field_errors['currency_id'] = 'Please select a valid currency from the dropdown.'
            else:
                selected_currency = Currency.objects.filter(id=int(currency_id), is_active=True).first()
                if not selected_currency:
                    field_errors['currency_id'] = 'Selected currency is invalid or inactive.'

            if not timezone_val:
                field_errors['timezone'] = 'Timezone is required.'

            if user_is_super_admin and sa_email and '@' not in sa_email:
                field_errors['super_admin_email'] = 'Please enter a valid email address.'

            if not field_errors:
                with transaction.atomic():
                    global_setting.country = selected_country
                    global_setting.currency = selected_currency
                    global_setting.default_country = selected_country.name
                    global_setting.default_currency = selected_currency.code
                    global_setting.currency_symbol = selected_currency.symbol
                    global_setting.timezone = timezone_val
                    global_setting.require_sample_approval_default = require_sample
                    global_setting.save()

                    audit_changes = {
                        'country': selected_country.name,
                        'currency': selected_currency.code,
                        'timezone': timezone_val,
                        'require_sample_approval_default': require_sample,
                    }

                    if user_is_super_admin and (sa_email or sa_app_pass):
                        mail_cfg = SystemMailSettings.get_solo()
                        if not mail_cfg.owner_id:
                            mail_cfg.owner = request.user
                        if sa_email:
                            mail_cfg.sender_email = sa_email
                        if sa_app_pass:
                            mail_cfg.set_app_password(sa_app_pass)
                        mail_cfg.is_active = True
                        mail_cfg.updated_by = request.user
                        mail_cfg.save()
                        audit_changes['super_admin_mailer'] = mail_cfg.sender_email

                    log_audit(
                        user=request.user,
                        action='UPDATE',
                        model_name='GlobalSetting',
                        object_id=global_setting.id,
                        object_repr=str(global_setting),
                        changes=audit_changes,
                        ip_address=get_client_ip(request),
                    )
                messages.success(request, f"Global defaults updated ({selected_country.name} / {selected_currency.code}).")
                return redirect('core:settings')

        elif form_type == 'add_country':
            active_ui_tab = 'localization'
            c_name = request.POST.get('country_name', '').strip()
            c_code = request.POST.get('country_code', '').strip().upper()
            c_phone = request.POST.get('phone_code', '').strip()

            if not c_name:
                field_errors['country_name'] = 'Country name is required.'
            elif Country.objects.filter(name__iexact=c_name).exists():
                field_errors['country_name'] = 'This country already exists.'

            if not c_code or len(c_code) > 10:
                field_errors['country_code'] = 'Valid ISO code (e.g., BD, US, DE) is required.'
            elif Country.objects.filter(code__iexact=c_code).exists():
                field_errors['country_code'] = 'This country code already exists.'

            if not field_errors:
                with transaction.atomic():
                    country = Country.objects.create(
                        name=c_name,
                        code=c_code,
                        phone_code=c_phone,
                        is_active=True,
                    )
                    log_audit(
                        user=request.user,
                        action='CREATE',
                        model_name='Country',
                        object_id=country.id,
                        object_repr=str(country),
                        changes={'name': c_name, 'code': c_code, 'phone_code': c_phone},
                        ip_address=get_client_ip(request),
                    )
                messages.success(request, f"Country '{country.name} ({country.code})' added and available across all apps.")
                return redirect('/settings/?tab=localization')

        elif form_type == 'add_currency':
            active_ui_tab = 'localization'
            cur_name = request.POST.get('currency_name', '').strip()
            cur_code = request.POST.get('currency_code', '').strip().upper()
            cur_symbol = request.POST.get('currency_symbol', '').strip()

            if not cur_name:
                field_errors['currency_name'] = 'Currency name is required.'
            if not cur_code or len(cur_code) > 10:
                field_errors['currency_code'] = 'Valid currency code (e.g., BDT, USD, EUR) is required.'
            elif Currency.objects.filter(code__iexact=cur_code).exists():
                field_errors['currency_code'] = 'This currency code already exists.'
            if not cur_symbol:
                field_errors['currency_symbol'] = 'Currency symbol (e.g., ৳, $) is required.'

            if not field_errors:
                with transaction.atomic():
                    currency = Currency.objects.create(
                        name=cur_name,
                        code=cur_code,
                        symbol=cur_symbol,
                        is_active=True,
                    )
                    log_audit(
                        user=request.user,
                        action='CREATE',
                        model_name='Currency',
                        object_id=currency.id,
                        object_repr=str(currency),
                        changes={'name': cur_name, 'code': cur_code, 'symbol': cur_symbol},
                        ip_address=get_client_ip(request),
                    )
                messages.success(request, f"Currency '{currency.code} ({currency.symbol})' added and available across all apps.")
                return redirect('/settings/?tab=localization')

    countries = Country.objects.all().order_by('name')
    currencies = Currency.objects.all().order_by('code')
    sequences = IDSequence.objects.all().order_by('code')
    recent_logs = AuditLog.objects.select_related('user').all()[:20]

    context = {
        'active_app': 'core',
        'active_tab': 'settings',
        'active_ui_tab': active_ui_tab,
        'is_super_admin': user_is_super_admin,
        'super_mail_settings': SystemMailSettings.get_solo() if user_is_super_admin else None,
        'company': company,
        'global_setting': global_setting,
        'countries': countries,
        'currencies': currencies,
        'sequences': sequences,
        'recent_logs': recent_logs,
        'field_errors': field_errors,
    }
    return render(request, 'core/settings.html', context)


def _format_changes_readable(changes):
    """
    Converts raw dictionary/JSON changes into clean, human-readable text for non-technical users.
    """
    if not changes:
        return '-'

    if isinstance(changes, str):
        try:
            changes = json.loads(changes)
        except Exception:
            return changes

    if not isinstance(changes, dict):
        return str(changes)

    label_map = {
        'name': 'Name',
        'email': 'Email',
        'phone': 'Phone',
        'country': 'Country',
        'default_country': 'Default Country',
        'currency': 'Currency',
        'default_currency': 'Default Currency',
        'timezone': 'Timezone',
        'require_sample_approval_default': 'Sample Approval Required',
        'code': 'Code',
        'phone_code': 'Dial Code',
        'symbol': 'Symbol',
        'grand_total': 'Total Amount',
        'winner': 'Awarded Vendor',
        'po': 'Purchase Order',
        'invoice': 'Commercial Invoice',
        'good': 'Good Bags',
        'damaged': 'Damaged Bags',
        'remaining': 'Remaining Bags',
        'good_qty': 'Good Output Qty',
        'status': 'Status',
    }

    parts = []
    for k, v in changes.items():
        nice_key = label_map.get(str(k), str(k).replace('_', ' ').title())
        if isinstance(v, bool):
            nice_val = 'Yes' if v else 'No'
        elif v is None or v == '':
            nice_val = 'None'
        else:
            nice_val = str(v)
        parts.append(f"{nice_key}: {nice_val}")

    return ' • '.join(parts) if parts else '-'


@erp_access_required()
def audit_log_view(request):
    """
    Tracks who performed which action across the entire ERP system, with search, date/action/model filters, and .xlsx export.
    """
    action_filter = request.GET.get('action', '').strip().upper()
    model_filter = request.GET.get('model', '').strip()
    search_q = request.GET.get('q', '').strip()
    start_date_str = request.GET.get('start_date', '').strip()
    end_date_str = request.GET.get('end_date', '').strip()

    logs_qs = AuditLog.objects.select_related('user').all()
    if action_filter:
        logs_qs = logs_qs.filter(action__iexact=action_filter)
    else:
        logs_qs = logs_qs.exclude(action__in=('LOGIN', 'LOGOUT'))

    if model_filter:
        logs_qs = logs_qs.filter(model_name__iexact=model_filter)
    if start_date_str:
        s_date = parse_date(start_date_str)
        if s_date:
            logs_qs = logs_qs.filter(created_at__date__gte=s_date)
    if end_date_str:
        e_date = parse_date(end_date_str)
        if e_date:
            logs_qs = logs_qs.filter(created_at__date__lte=e_date)
    if search_q:
        logs_qs = logs_qs.filter(
            Q(user__username__icontains=search_q) |
            Q(action__icontains=search_q) |
            Q(model_name__icontains=search_q) |
            Q(object_repr__icontains=search_q) |
            Q(object_id__icontains=search_q)
        )

    if request.GET.get('export') == 'audit_logs':
        headers = ['Timestamp', 'Performed By', 'Action', 'Module / Model', 'Record ID', 'Record Details', 'Changes', 'IP Address']
        rows = [
            [
                log.created_at.strftime('%Y-%m-%d %H:%M:%S'),
                log.user.username if log.user else 'System',
                log.action,
                log.model_name,
                log.object_id or '',
                log.object_repr,
                _format_changes_readable(log.changes),
                log.ip_address or '',
            ]
            for log in logs_qs[:1000]
        ]
        return export_queryset_to_excel_csv('ERP_Audit_Log', headers, rows)

    actions_list = sorted(set(AuditLog.objects.values_list('action', flat=True)))
    models_list = sorted(set(AuditLog.objects.values_list('model_name', flat=True)))

    formatted_logs = []
    for log in logs_qs[:200]:
        formatted_logs.append({
            'created_at': log.created_at,
            'user': log.user,
            'action': log.action,
            'model_name': log.model_name,
            'object_id': log.object_id,
            'object_repr': log.object_repr,
            'changes_readable': _format_changes_readable(log.changes),
            'ip_address': log.ip_address,
        })

    return render(request, 'core/audit_log.html', {
        'active_app': 'core',
        'active_tab': 'audit_log',
        'logs': formatted_logs,
        'actions_list': actions_list,
        'models_list': models_list,
        'action_filter': action_filter,
        'model_filter': model_filter,
        'search_q': search_q,
        'start_date': start_date_str,
        'end_date': end_date_str,
        'total_logs_count': logs_qs.count(),
    })


# ==============================================================================
# SUBSCRIPTION, BILLING, DUE & NOTICE (SUPER ADMIN CONTROL + ADMIN VIEW)
# ==============================================================================

def _is_admin_or_super_admin(user):
    if is_super_admin_user(user):
        return True
    profile = get_or_create_user_profile(user)
    return bool(
        profile
        and not profile.is_archived
        and profile.role
        and profile.role.is_active
        and profile.role.code == 'admin'
    )


def _get_billing_totals():
    total_billed = BillingTransaction.objects.aggregate(
        total=Sum('amount')
    )['total'] or Decimal('0.00')
    total_paid = BillingTransaction.objects.filter(entry_type='PAYMENT').aggregate(
        total=Sum('amount')
    )['total'] or Decimal('0.00')
    current_due = BillingTransaction.objects.filter(entry_type='DUE').aggregate(
        total=Sum('amount')
    )['total'] or Decimal('0.00')
    return total_billed, total_paid, current_due


def _ensure_current_month_due(config, actor=None):
    """চলতি মাসের বিল না থাকলে অটোমেটিক তৈরি করবে (প্রতি মাসে ১টি লিস্ট)।"""
    if not config or not config.monthly_fee or config.monthly_fee <= 0:
        return False, None
    current_month_label = timezone.localtime(timezone.now()).strftime('%B %Y')
    existing = BillingTransaction.objects.filter(
        billing_month__iexact=current_month_label,
    ).first()
    if existing:
        return False, existing

    with transaction.atomic():
        inv_no = generate_reference_id('BILL_DUE', default_prefix='BILL', include_year=True, padding=5)
        tx = BillingTransaction.objects.create(
            invoice_number=inv_no,
            entry_type='DUE',
            billing_month=current_month_label,
            amount=config.monthly_fee,
            payment_method='',
            reference_note='Auto-generated monthly bill (Day 1)',
            created_by=actor if (actor and getattr(actor, 'is_authenticated', False)) else None,
        )
        return True, tx


@erp_access_required()
def subscription_billing_view(request):
    if not _is_admin_or_super_admin(request.user):
        messages.error(request, 'Only Super Admin and Admin can access Subscription & Billing.')
        return redirect('core:dashboard_placeholder')

    config = SubscriptionBillingConfig.get_solo()
    _ensure_current_month_due(config, actor=request.user)

    total_due_added, total_paid, current_due = _get_billing_totals()

    # Calculate carry-forward previous due chronologically (oldest -> newest)
    current_month_label = timezone.localtime(timezone.now()).strftime('%B %Y').lower()
    all_tx_asc = list(BillingTransaction.objects.select_related('created_by').order_by('created_at', 'id'))
    running_prev_due = Decimal('0.00')
    for tx in all_tx_asc:
        is_current_month = (tx.billing_month or '').strip().lower() == current_month_label
        tx.prev_due = running_prev_due

        if tx.entry_type == 'PAYMENT':
            tx.display_status = 'PAID'
            tx.total_payable = tx.amount
        else:
            tx.display_status = 'DRAFT' if is_current_month else 'DUE'
            tx.total_payable = tx.amount + running_prev_due
            running_prev_due += tx.amount

    transactions = list(reversed(all_tx_asc))[:100]
    notices = BillingNotice.objects.select_related('created_by', 'acknowledged_by').all()[:30]

    return render(request, 'core/subscription_billing.html', {
        'active_app': 'core',
        'active_tab': 'subscription_billing',
        'is_super_admin': is_super_admin_user(request.user),
        'config': config,
        'total_due_added': total_due_added,
        'total_paid': total_paid,
        'current_due': current_due,
        'transactions': transactions,
        'notices': notices,
        'current_month_display': timezone.localtime(timezone.now()).strftime('%B %Y'),
    })


@erp_access_required()
@require_POST
def billing_config_save_view(request):
    if not is_super_admin_user(request.user):
        raise PermissionDenied('Only Super Admin can update billing configuration.')

    config = SubscriptionBillingConfig.get_solo()
    company_name = (request.POST.get('company_name') or '').strip() or 'BSK Bangladesh LTD'
    currency_symbol = (request.POST.get('currency_symbol') or config.currency_symbol or '৳').strip()[:10]
    payment_instructions = (request.POST.get('payment_instructions') or '').strip()

    try:
        monthly_fee = Decimal((request.POST.get('monthly_fee') or '0').strip())
        if monthly_fee < 0:
            raise InvalidOperation()
    except InvalidOperation:
        messages.error(request, 'Please enter a valid monthly fee.')
        return redirect('core:subscription_billing')

    try:
        due_start = max(1, min(int(request.POST.get('due_day_start') or 5), 28))
        due_end = max(due_start, min(int(request.POST.get('due_day_end') or 10), 31))
    except ValueError:
        due_start, due_end = 5, 10

    with transaction.atomic():
        config.company_name = company_name
        config.monthly_fee = monthly_fee
        config.due_day_start = due_start
        config.due_day_end = due_end
        config.currency_symbol = currency_symbol
        config.payment_instructions = payment_instructions
        config.updated_by = request.user
        config.save()

        log_audit(
            user=request.user,
            action='UPDATE',
            model_name='SubscriptionBillingConfig',
            object_id=config.id,
            object_repr=f"Monthly Fee {currency_symbol}{monthly_fee} ({due_start}-{due_end})",
            ip_address=get_client_ip(request),
        )

    messages.success(request, 'Billing settings & payment account info updated.')
    return redirect('core:subscription_billing')


@erp_access_required()
@require_POST
def billing_add_entry_view(request):
    """Generate বাটনে ক্লিক করলে চলতি মাসের বিল তৈরি না থাকলে তৈরি করবে।"""
    if not is_super_admin_user(request.user):
        raise PermissionDenied('Only Super Admin can generate monthly bills.')

    config = SubscriptionBillingConfig.get_solo()
    if not config.monthly_fee or config.monthly_fee <= 0:
        messages.error(request, 'Please set a Monthly Fee greater than 0 first.')
        return redirect('core:subscription_billing')

    created, tx = _ensure_current_month_due(config, actor=request.user)
    if created and tx:
        log_audit(
            user=request.user,
            action='CREATE',
            model_name='BillingTransaction',
            object_id=tx.id,
            object_repr=f"Generated {tx.invoice_number} ({tx.billing_month})",
            ip_address=get_client_ip(request),
        )
        messages.success(request, f"Monthly bill generated for {tx.billing_month} ({tx.invoice_number}).")
    else:
        month_name = tx.billing_month if tx else timezone.localtime(timezone.now()).strftime('%B %Y')
        messages.info(request, f"Bill for {month_name} already exists in the list.")

    return redirect('core:subscription_billing')


@erp_access_required()
@require_POST
def billing_mark_paid_view(request, pk):
    """লিস্ট থেকে সরাসরি Draft / Due বা Paid সিলেক্ট করে Method, TrxID ও Note আপডেট করবে।"""
    if not is_super_admin_user(request.user):
        raise PermissionDenied('Only Super Admin can update payment status.')

    tx = get_object_or_404(BillingTransaction, pk=pk)
    new_status = (request.POST.get('entry_type') or 'PAYMENT').strip().upper()
    payment_method = (request.POST.get('payment_method') or '').strip()
    trx_id = (request.POST.get('transaction_id') or '').strip()
    note = (request.POST.get('note') or '').strip()

    try:
        amount = Decimal((request.POST.get('amount') or str(tx.amount)).strip())
        if amount <= 0:
            raise InvalidOperation()
    except InvalidOperation:
        messages.error(request, 'Please enter a valid amount.')
        return redirect('core:subscription_billing')

    ref_parts = []
    if trx_id:
        ref_parts.append(f"TrxID: {trx_id}")
    if note:
        ref_parts.append(note)
    reference_note = " | ".join(ref_parts)

    with transaction.atomic():
        tx.entry_type = 'PAYMENT' if new_status == 'PAYMENT' else 'DUE'
        tx.amount = amount
        tx.payment_method = payment_method if tx.entry_type == 'PAYMENT' else ''
        tx.reference_note = reference_note or ('Paid' if tx.entry_type == 'PAYMENT' else 'Unpaid Due')
        tx.save()

        log_audit(
            user=request.user,
            action='UPDATE',
            model_name='BillingTransaction',
            object_id=tx.id,
            object_repr=f"{tx.invoice_number} ({tx.billing_month} -> {tx.entry_type})",
            ip_address=get_client_ip(request),
        )

    status_lbl = 'Paid' if tx.entry_type == 'PAYMENT' else 'Due'
    messages.success(request, f"{tx.billing_month} updated to {status_lbl}.")
    return redirect('core:subscription_billing')


@erp_access_required()
@require_POST
def billing_entry_edit_view(request, pk):
    if not is_super_admin_user(request.user):
        raise PermissionDenied('Only Super Admin can edit billing entries.')

    tx = get_object_or_404(BillingTransaction, pk=pk)
    entry_type = (request.POST.get('entry_type') or tx.entry_type).strip().upper()
    billing_month = (request.POST.get('billing_month') or tx.billing_month).strip()
    payment_method = (request.POST.get('payment_method') or '').strip()
    reference_note = (request.POST.get('reference_note') or '').strip()

    try:
        amount = Decimal((request.POST.get('amount') or '0').strip())
        if amount <= 0:
            raise InvalidOperation()
    except InvalidOperation:
        messages.error(request, 'Please enter a valid amount greater than 0.')
        return redirect('core:subscription_billing')

    with transaction.atomic():
        if entry_type in ('DUE', 'PAYMENT'):
            tx.entry_type = entry_type
        if billing_month:
            tx.billing_month = billing_month
        tx.amount = amount
        tx.payment_method = payment_method
        tx.reference_note = reference_note
        tx.save()

        log_audit(
            user=request.user,
            action='UPDATE',
            model_name='BillingTransaction',
            object_id=tx.id,
            object_repr=f"{tx.invoice_number} ({tx.entry_type}: {tx.amount})",
            ip_address=get_client_ip(request),
        )

    messages.success(request, f"Billing entry {tx.invoice_number} updated.")
    return redirect('core:subscription_billing')


@erp_access_required()
@require_POST
def billing_entry_delete_view(request, pk):
    if not is_super_admin_user(request.user):
        raise PermissionDenied('Only Super Admin can delete billing entries.')

    tx = get_object_or_404(BillingTransaction, pk=pk)
    inv_no = tx.invoice_number
    tx_id = tx.id

    with transaction.atomic():
        tx.delete()
        log_audit(
            user=request.user,
            action='DELETE',
            model_name='BillingTransaction',
            object_id=tx_id,
            object_repr=f"Deleted {inv_no}",
            ip_address=get_client_ip(request),
        )

    messages.success(request, f"Billing entry {inv_no} deleted.")
    return redirect('core:subscription_billing')


@erp_access_required()
@require_POST
def billing_send_notice_view(request):
    if not is_super_admin_user(request.user):
        raise PermissionDenied('Only Super Admin can send billing notices.')

    title = (request.POST.get('title') or '').strip()
    message_text = (request.POST.get('message') or '').strip()

    if not title or not message_text:
        messages.error(request, 'Notice title and message are required.')
        return redirect('core:subscription_billing')

    with transaction.atomic():
        BillingNotice.objects.filter(is_active=True).update(is_active=False)
        notice = BillingNotice.objects.create(
            title=title,
            message=message_text,
            is_active=True,
            is_acknowledged=False,
            created_by=request.user,
        )
        log_audit(
            user=request.user,
            action='CREATE',
            model_name='BillingNotice',
            object_id=notice.id,
            object_repr=notice.title,
            ip_address=get_client_ip(request),
        )

    messages.success(request, 'Notice sent! Admin will see an automatic popup.')
    return redirect('core:subscription_billing')


@erp_access_required()
@require_POST
def billing_ack_notice_view(request, pk):
    if not _is_admin_or_super_admin(request.user):
        raise PermissionDenied('Only Super Admin and Admin can acknowledge billing notices.')

    notice = get_object_or_404(BillingNotice, pk=pk)
    notice.is_acknowledged = True
    notice.acknowledged_by = request.user
    notice.acknowledged_at = timezone.now()
    notice.save(update_fields=['is_acknowledged', 'acknowledged_by', 'acknowledged_at'])
    next_url = (request.POST.get('next') or '').strip()
    if next_url.startswith('/') and not next_url.startswith('//'):
        return redirect(next_url)
    return redirect('core:subscription_billing')