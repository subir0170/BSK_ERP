"""
Views for Accounting & Financial ERP App (BSK Bag Manufacturing ERP):
- Uses core.permissions.erp_access_required, core.services.log_audit & core.excel_utils.export_queryset_to_excel_csv
- Safe cross-app integration with Manufacturing (ProductionOrder), Inventory (Warehouse/Stock),
  Procurement (Vendor/Supplier & PO), Sales (Customer/Buyer & SO), and HRM (PayrollItem)
- No Permanent Delete: Edit & Archive/Restore Only
"""

import csv
import io
from datetime import date, datetime, timedelta
from decimal import Decimal
import openpyxl
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.permissions import erp_access_required
from core.services import log_audit
from core.excel_utils import export_queryset_to_excel_csv
from hrm.models import Department, EmployeeGrade, PayrollItem
from inventory.models import Warehouse
from manufacturing.models import ProductionOrder

from .models import (
    Account,
    FixedAsset,
    JournalEntry,
    JournalLine,
    ensure_default_chart_of_accounts,
    safe_get_model,
    sync_erp_transactions_to_accounting,
    to_dec,
)


def _safe_payslip_url(item_pk):
    for name in ('hrm:payslip_pdf', 'hrm:payslip_print'):
        try:
            return reverse(name, args=[item_pk])
        except NoReverseMatch:
            continue
    return reverse('hrm:payroll')


def _resolve_date_range(request):
    today = timezone.localdate()
    period = request.GET.get('period', '30d').strip()
    month_val = request.GET.get('month', '').strip()
    custom_start = request.GET.get('start_date', '').strip()
    custom_end = request.GET.get('end_date', '').strip()

    if month_val and '-' in month_val:
        try:
            yr, mn = map(int, month_val.split('-'))
            start_d = date(yr, mn, 1)
            end_d = (date(yr + 1, 1, 1) - timedelta(days=1)) if mn == 12 else (date(yr, mn + 1, 1) - timedelta(days=1))
            return start_d, end_d, 'month', month_val, start_d.strftime('%B %Y')
        except Exception:
            pass

    if custom_start and custom_end:
        try:
            start_d = datetime.strptime(custom_start, '%Y-%m-%d').date()
            end_d = datetime.strptime(custom_end, '%Y-%m-%d').date()
            return start_d, end_d, 'custom', '', f"{start_d.strftime('%d %b %Y')} — {end_d.strftime('%d %b %Y')}"
        except Exception:
            pass

    if period == 'today':
        return today, today, 'today', '', f"Today ({today.strftime('%d %b %Y')})"
    if period == '7d':
        return today - timedelta(days=6), today, '7d', '', 'Last 7 Days'
    if period == 'this_month':
        return date(today.year, today.month, 1), today, 'this_month', '', f"This Month ({today.strftime('%B %Y')})"
    if period == 'last_month':
        first_this = date(today.year, today.month, 1)
        last_prev = first_this - timedelta(days=1)
        first_prev = date(last_prev.year, last_prev.month, 1)
        return first_prev, last_prev, 'last_month', '', f"Last Month ({first_prev.strftime('%B %Y')})"
    if period == 'all':
        return None, None, 'all', '', 'All Time'

    return today - timedelta(days=29), today, '30d', '', 'Last 30 Days'


def _get_net_inventory_valuation(end_date=None, wo_id=None):
    """Calculate live inventory value safely from inventory.Stock minus manual write-offs."""
    gross_physical_inv = Decimal('0.00')
    Stock = safe_get_model('inventory', ['Stock'])
    if Stock:
        for st in Stock.objects.select_related('raw_material', 'product').all():
            qty = to_dec(getattr(st, 'quantity', 0))
            if qty <= 0:
                continue
            unit_cost = Decimal('0.00')
            if getattr(st, 'raw_material', None):
                unit_cost = to_dec(getattr(st.raw_material, 'unit_cost', 0))
            elif getattr(st, 'product', None):
                unit_cost = to_dec(
                    getattr(st.product, 'unit_cost', None)
                    or getattr(st.product, 'cost_price', None)
                    or getattr(st.product, 'selling_price', 0)
                )
            gross_physical_inv += (qty * unit_cost)
        gross_physical_inv = gross_physical_inv.quantize(Decimal('0.01'))

    loss_qs = JournalLine.objects.filter(
        account__code='1040',
        journal__is_posted=True,
        journal__is_archived=False,
        journal__entry_type='INVENTORY_LOSS',
    )
    if end_date:
        loss_qs = loss_qs.filter(journal__entry_date__lte=end_date)
    if wo_id:
        loss_qs = loss_qs.filter(journal__work_order_id=wo_id)

    manual_writeoff = (loss_qs.aggregate(s=Sum('credit'))['s'] or Decimal('0.00')).quantize(Decimal('0.01'))
    net_val = max(gross_physical_inv - manual_writeoff, Decimal('0.00')).quantize(Decimal('0.01'))
    return gross_physical_inv, manual_writeoff, net_val


def _get_supplier_party_summary(supplier_id=None):
    SupplierModel = safe_get_model('procurement', ['Vendor', 'Supplier'])
    PurchaseOrder = safe_get_model('procurement', ['PurchaseOrder'])
    if not SupplierModel:
        return []

    qs = SupplierModel.objects.all().order_by('name')
    if supplier_id:
        qs = qs.filter(pk=supplier_id)

    out = []
    for sup in qs:
        purchased = Decimal('0.00')
        if PurchaseOrder:
            po_qs = PurchaseOrder.objects.exclude(status='CANCELLED')
            if hasattr(PurchaseOrder, 'vendor'):
                po_qs = po_qs.filter(vendor=sup)
            elif hasattr(PurchaseOrder, 'supplier'):
                po_qs = po_qs.filter(supplier=sup)
            else:
                po_qs = po_qs.none()
            for po in po_qs:
                purchased += to_dec(getattr(po, 'total_amount', None) or getattr(po, 'grand_total', 0))

        paid = (
            JournalLine.objects.filter(
                journal__is_posted=True,
                journal__is_archived=False,
                account__code='2010',
                journal__party_type='SUPPLIER',
                journal__party_id=sup.pk,
            ).aggregate(s=Sum('debit'))['s']
            or Decimal('0.00')
        ).quantize(Decimal('0.01'))
        due = max(purchased - paid, Decimal('0.00')).quantize(Decimal('0.01'))
        out.append({
            'id': sup.pk,
            'name': sup.name,
            'phone': getattr(sup, 'phone', '') or getattr(sup, 'email', ''),
            'purchased': purchased.quantize(Decimal('0.01')),
            'paid': paid,
            'due': due,
        })
    return out


def _get_buyer_party_summary(buyer_id=None, search_q=''):
    BuyerModel = safe_get_model('sales', ['Customer', 'Buyer'])
    SalesOrder = safe_get_model('sales', ['SalesOrder'])
    if not BuyerModel:
        return []

    qs = BuyerModel.objects.all().order_by('name')
    if buyer_id:
        qs = qs.filter(pk=buyer_id)
    if search_q:
        qs = qs.filter(Q(name__icontains=search_q))

    out = []
    for buyer in qs[:60]:
        billed = Decimal('0.00')
        if SalesOrder:
            so_qs = SalesOrder.objects.exclude(status='CANCELLED')
            if hasattr(SalesOrder, 'customer'):
                so_qs = so_qs.filter(customer=buyer)
            elif hasattr(SalesOrder, 'buyer'):
                so_qs = so_qs.filter(buyer=buyer)
            else:
                so_qs = so_qs.none()
            for so in so_qs:
                billed += to_dec(
                    getattr(so, 'total_amount', None)
                    or getattr(so, 'total_value', None)
                    or getattr(so, 'grand_total', 0)
                )
        out.append({
            'id': buyer.pk,
            'name': buyer.name,
            'phone': getattr(buyer, 'phone', '') or getattr(buyer, 'country', '') or getattr(buyer, 'email', ''),
            'total_billed': billed.quantize(Decimal('0.01')),
        })
    return out


def _build_core_financial_ctx(request, active_tab='dashboard'):
    sync_erp_transactions_to_accounting()
    start_date, end_date, active_period, selected_month, period_label = _resolve_date_range(request)

    wo_id_str = request.GET.get('wo_id', '').strip()
    wo_filter = int(wo_id_str) if wo_id_str.isdigit() else None
    selected_work_order = ProductionOrder.objects.filter(pk=wo_filter).first() if wo_filter else None

    supplier_id_str = request.GET.get('supplier_id', '').strip()
    supplier_filter = int(supplier_id_str) if supplier_id_str.isdigit() else None

    buyer_id_str = request.GET.get('buyer_id', '').strip()
    buyer_filter = int(buyer_id_str) if buyer_id_str.isdigit() else None

    entry_type_filter = request.GET.get('entry_type', '').strip()
    search_q = request.GET.get('q', '').strip()

    accounts = Account.objects.filter(is_active=True).order_by('code')
    expense_accounts = accounts.filter(account_type='EXPENSE').exclude(sub_type='COGS')
    cash_bank_accounts = accounts.filter(sub_type='CASH_BANK')

    party_type = 'SUPPLIER' if supplier_filter else ('BUYER' if buyer_filter else None)
    party_id = supplier_filter or buyer_filter

    bal_kwargs = {
        'work_order_id': wo_filter,
        'party_type': party_type,
        'party_id': party_id,
        'entry_type': entry_type_filter or None,
    }

    revenue_accounts = []
    total_revenue = Decimal('0.00')
    for acc in accounts.filter(account_type='INCOME'):
        bal = acc.get_balance(start_date, end_date, **bal_kwargs)
        revenue_accounts.append({'account': acc, 'amount': bal})
        total_revenue += bal

    cogs_accounts = []
    total_cogs = Decimal('0.00')
    for acc in accounts.filter(account_type='EXPENSE', sub_type='COGS'):
        bal = acc.get_balance(start_date, end_date, **bal_kwargs)
        cogs_accounts.append({'account': acc, 'amount': bal})
        total_cogs += bal

    gross_profit = (total_revenue - total_cogs).quantize(Decimal('0.01'))

    operating_expenses = []
    total_opex = Decimal('0.00')
    for acc in expense_accounts:
        bal = acc.get_balance(start_date, end_date, **bal_kwargs)
        operating_expenses.append({'account': acc, 'amount': bal})
        total_opex += bal

    active_assets = FixedAsset.objects.select_related('warehouse').filter(is_archived=False)
    days_in_period = ((end_date - start_date).days + 1) if (start_date and end_date) else 30
    has_party_or_wo = any([wo_filter, supplier_filter, buyer_filter, entry_type_filter])
    period_depreciation = (
        Decimal('0.00')
        if has_party_or_wo
        else sum(
            ((fa.annual_depreciation * Decimal(str(days_in_period)) / Decimal('365.25')) for fa in active_assets if fa.status == 'ACTIVE'),
            Decimal('0.00'),
        ).quantize(Decimal('0.01'))
    )

    total_expenses_with_dep = (total_opex + period_depreciation).quantize(Decimal('0.01'))
    net_profit = (gross_profit - total_expenses_with_dep).quantize(Decimal('0.01'))
    profit_margin = (
        ((net_profit / total_revenue) * Decimal('100.0')).quantize(Decimal('0.1'))
        if total_revenue > 0
        else Decimal('0.0')
    )

    gross_inventory_value, manual_inventory_writeoff, live_inventory_value = _get_net_inventory_valuation(end_date, wo_filter)
    total_fixed_asset_nbv = sum(
        (fa.net_book_value for fa in active_assets if fa.status != 'DISPOSED'), Decimal('0.00')
    ).quantize(Decimal('0.01'))

    bs_assets = []
    total_assets = Decimal('0.00')
    cash_and_bank_total = Decimal('0.00')
    for acc in accounts.filter(account_type='ASSET'):
        if acc.code == '1040' and not supplier_filter and not buyer_filter:
            bal = live_inventory_value
        elif acc.code == '1060' and not has_party_or_wo:
            bal = total_fixed_asset_nbv
        else:
            bal = acc.get_balance(None, end_date, **bal_kwargs)
        if acc.sub_type == 'CASH_BANK':
            cash_and_bank_total += bal
        bs_assets.append({'account': acc, 'amount': bal})
        total_assets += bal

    suppliers_summary = _get_supplier_party_summary(supplier_filter)
    live_supplier_due = sum((s['due'] for s in suppliers_summary), Decimal('0.00')).quantize(Decimal('0.01'))

    bs_liabilities = []
    total_liabilities = Decimal('0.00')
    vat_tax_payable_total = Decimal('0.00')
    for acc in accounts.filter(account_type='LIABILITY'):
        bal = live_supplier_due if (acc.code == '2010' and not wo_filter and not buyer_filter) else acc.get_balance(None, end_date, **bal_kwargs)
        if acc.sub_type == 'TAX':
            vat_tax_payable_total += bal
        bs_liabilities.append({'account': acc, 'amount': bal})
        total_liabilities += bal

    bs_equity = []
    total_equity_base = Decimal('0.00')
    for acc in accounts.filter(account_type='EQUITY'):
        bal = acc.get_balance(None, end_date, **bal_kwargs)
        if acc.code == '3020':
            bal = -abs(bal)
        bs_equity.append({'account': acc, 'amount': bal})
        total_equity_base += bal

    retained_surplus = (total_assets - total_liabilities - total_equity_base).quantize(Decimal('0.01'))
    total_equity = (total_equity_base + retained_surplus).quantize(Decimal('0.01'))
    total_liabilities_and_equity = (total_liabilities + total_equity).quantize(Decimal('0.01'))

    label_parts = [period_label]
    if selected_work_order:
        label_parts.append(f"WO: {selected_work_order.reference_id}")

    return {
        'active_app': 'accounting',
        'active_tab': active_tab,
        'start_date_obj': start_date,
        'end_date_obj': end_date,
        'wo_filter': wo_filter,
        'supplier_filter': supplier_filter,
        'buyer_filter': buyer_filter,
        'bal_kwargs': bal_kwargs,
        'active_period': active_period,
        'selected_month': selected_month,
        'period_label': ' • '.join(label_parts),
        'start_date': start_date.strftime('%Y-%m-%d') if start_date else '',
        'end_date': end_date.strftime('%Y-%m-%d') if end_date else '',
        'selected_wo_id': wo_id_str,
        'selected_work_order': selected_work_order,
        'all_work_orders': ProductionOrder.objects.select_related('product').all()[:80],
        'selected_supplier_id': supplier_id_str,
        'selected_buyer_id': buyer_id_str,
        'selected_entry_type': entry_type_filter,
        'entry_type_choices': JournalEntry.ENTRY_TYPE_CHOICES,
        'search_q': search_q,
        'accounts': accounts,
        'expense_accounts': expense_accounts,
        'cash_bank_accounts': cash_bank_accounts,
        'total_revenue': total_revenue,
        'total_cogs': total_cogs,
        'gross_profit': gross_profit,
        'total_opex': total_expenses_with_dep,
        'net_profit': net_profit,
        'profit_margin': profit_margin,
        'cash_and_bank_total': cash_and_bank_total,
        'live_supplier_due': live_supplier_due,
        'gross_inventory_value': gross_inventory_value,
        'manual_inventory_writeoff': manual_inventory_writeoff,
        'live_inventory_value': live_inventory_value,
        'vat_tax_payable_total': vat_tax_payable_total,
        'revenue_accounts': revenue_accounts,
        'cogs_accounts': cogs_accounts,
        'operating_expenses': operating_expenses,
        'period_depreciation': period_depreciation,
        'bs_assets': bs_assets,
        'total_assets': total_assets,
        'bs_liabilities': bs_liabilities,
        'total_liabilities': total_liabilities,
        'bs_equity': bs_equity,
        'retained_surplus': retained_surplus,
        'total_equity': total_equity,
        'total_liabilities_and_equity': total_liabilities_and_equity,
        'suppliers': suppliers_summary,
        'total_fixed_asset_nbv': total_fixed_asset_nbv,
        'today_str': timezone.localdate().isoformat(),
    }


def _apply_journal_filters(qs, ctx):
    if ctx['start_date_obj']:
        qs = qs.filter(entry_date__gte=ctx['start_date_obj'])
    if ctx['end_date_obj']:
        qs = qs.filter(entry_date__lte=ctx['end_date_obj'])
    if ctx['wo_filter']:
        qs = qs.filter(work_order_id=ctx['wo_filter'])
    if ctx['supplier_filter']:
        qs = qs.filter(party_type='SUPPLIER', party_id=ctx['supplier_filter'])
    if ctx['buyer_filter']:
        qs = qs.filter(party_type='BUYER', party_id=ctx['buyer_filter'])
    if ctx['selected_entry_type']:
        qs = qs.filter(entry_type=ctx['selected_entry_type'])
    if ctx['search_q']:
        qs = qs.filter(
            Q(voucher_no__icontains=ctx['search_q'])
            | Q(item_name__icontains=ctx['search_q'])
            | Q(reference_no__icontains=ctx['search_q'])
            | Q(party_name__icontains=ctx['search_q'])
            | Q(narration__icontains=ctx['search_q'])
        )
    return qs


def _get_filtered_salary_report(request):
    pay_month = request.GET.get('pay_month', '').strip()
    pay_grade = request.GET.get('pay_grade', '').strip()
    pay_dept = request.GET.get('pay_dept', '').strip()
    pay_status = request.GET.get('pay_status', 'ALL').strip().upper()
    pay_sort = request.GET.get('pay_sort', 'month_desc').strip()

    qs = PayrollItem.objects.select_related(
        'payroll_run', 'employee', 'employee__department', 'employee__designation', 'employee__grade'
    ).all()

    if pay_month:
        qs = qs.filter(payroll_month=pay_month)

    if pay_grade == 'CUSTOM':
        qs = qs.filter(employee__grade__isnull=True)
    elif pay_grade.isdigit():
        qs = qs.filter(employee__grade_id=int(pay_grade))
    else:
        pay_grade = ''

    if pay_dept.isdigit():
        qs = qs.filter(employee__department_id=int(pay_dept))
    else:
        pay_dept = ''

    if pay_status == 'PAID':
        qs = qs.filter(Q(is_paid=True) | Q(payroll_run__status='PAID'))
    elif pay_status == 'LOCKED':
        qs = qs.filter(is_locked=True)
    elif pay_status == 'UNPAID':
        qs = qs.exclude(Q(is_paid=True) | Q(payroll_run__status='PAID'))
    else:
        pay_status = 'ALL'

    sort_map = {
        'month_desc': ('-payroll_month', 'employee__full_name'),
        'month_asc': ('payroll_month', 'employee__full_name'),
        'grade_asc': ('employee__grade__code', 'employee__full_name'),
        'grade_desc': ('-employee__grade__code', 'employee__full_name'),
        'net_desc': ('-net_salary', 'employee__full_name'),
        'net_asc': ('net_salary', 'employee__full_name'),
        'name_asc': ('employee__full_name', '-payroll_month'),
    }
    if pay_sort not in sort_map:
        pay_sort = 'month_desc'
    qs = qs.order_by(*sort_map[pay_sort])

    agg = qs.aggregate(
        total_net=Sum('net_salary'),
        total_gross=Sum('gross_salary'),
        loan_d=Sum('loan_deduction'),
        adv_d=Sum('advance_deduction'),
        unpaid_d=Sum('unpaid_leave_deduction'),
        other_d=Sum('other_deduction'),
    )
    total_net = (agg['total_net'] or Decimal('0.00')).quantize(Decimal('0.01'))
    total_paid = (
        qs.filter(Q(is_paid=True) | Q(payroll_run__status='PAID')).aggregate(s=Sum('net_salary'))['s']
        or Decimal('0.00')
    ).quantize(Decimal('0.01'))
    total_unpaid = (total_net - total_paid).quantize(Decimal('0.01'))
    total_deductions = (
        (agg['loan_d'] or Decimal('0.00'))
        + (agg['adv_d'] or Decimal('0.00'))
        + (agg['unpaid_d'] or Decimal('0.00'))
        + (agg['other_d'] or Decimal('0.00'))
    ).quantize(Decimal('0.01'))

    grade_breakdown = []
    for gb in qs.values('employee__grade__code', 'employee__grade__name').annotate(
        emp_count=Count('id'), total_net=Sum('net_salary')
    ).order_by('employee__grade__code'):
        code = gb['employee__grade__code']
        name = gb['employee__grade__name']
        grade_breakdown.append({
            'label': f"{code} — {name}" if code else 'Custom / Ungraded',
            'count': gb['emp_count'],
            'total_net': (gb['total_net'] or Decimal('0.00')).quantize(Decimal('0.01')),
        })

    available_months = list(
        PayrollItem.objects.values_list('payroll_month', flat=True).distinct().order_by('-payroll_month')
    )

    records_list = list(qs)
    for r in records_list:
        r.total_deduction_calc = (
            Decimal(r.loan_deduction or 0)
            + Decimal(r.advance_deduction or 0)
            + Decimal(r.unpaid_leave_deduction or 0)
            + Decimal(r.other_deduction or 0)
        ).quantize(Decimal('0.01'))
        r.payslip_url = _safe_payslip_url(r.pk)
        r.display_status = 'Paid' if (r.is_paid or r.payroll_run.status == 'PAID') else ('Confirmed' if r.is_locked else 'Draft')

    return {
        'salary_records': records_list,
        'salary_grades': EmployeeGrade.objects.filter(is_active=True).order_by('code'),
        'salary_departments': Department.objects.filter(is_active=True).order_by('name'),
        'available_months': available_months,
        'pay_month': pay_month,
        'pay_grade': pay_grade,
        'pay_dept': pay_dept,
        'pay_status': pay_status,
        'pay_sort': pay_sort,
        'grade_breakdown': grade_breakdown,
        'salary_summary': {
            'count': len(records_list),
            'total_net': total_net,
            'total_paid': total_paid,
            'total_unpaid': total_unpaid,
            'total_deductions': total_deductions,
        },
    }


# =========================================================
# 1. SEPARATE ACCOUNTING PAGES
# =========================================================

@erp_access_required()
def accounting_dashboard_view(request):
    ctx = _build_core_financial_ctx(request, active_tab='dashboard')
    return render(request, 'accounting/dashboard.html', ctx)


@erp_access_required()
def income_statement_view(request):
    ctx = _build_core_financial_ctx(request, active_tab='income_statement')
    wo_qs = ProductionOrder.objects.select_related('product', 'bom', 'sales_order').all()
    if ctx['wo_filter']:
        wo_qs = wo_qs.filter(pk=ctx['wo_filter'])

    project_costing_rows = []
    for wo in wo_qs[:50]:
        wo_rev = (
            JournalLine.objects.filter(
                journal__work_order=wo, journal__is_posted=True, journal__is_archived=False, account__account_type='INCOME'
            ).aggregate(s=Sum('credit'))['s']
            or Decimal('0.00')
        ).quantize(Decimal('0.01'))
        if wo_rev == Decimal('0.00') and wo.sales_order:
            wo_rev = to_dec(
                getattr(wo.sales_order, 'total_amount', None)
                or getattr(wo.sales_order, 'total_value', 0)
            )
        wo_jv_cost = (
            JournalLine.objects.filter(
                journal__work_order=wo, journal__is_posted=True, journal__is_archived=False, account__account_type='EXPENSE'
            ).aggregate(s=Sum('debit'))['s']
            or Decimal('0.00')
        ).quantize(Decimal('0.01'))

        bom_unit_cost = to_dec(getattr(wo.bom, 'estimated_material_cost_per_unit', 0)) + to_dec(getattr(wo.bom, 'labor_cost_per_unit', 0))
        bom_cost = (bom_unit_cost * to_dec(wo.target_quantity)).quantize(Decimal('0.01'))
        exact_cost = wo_jv_cost if wo_jv_cost > 0 else bom_cost
        buyer_name = '-'
        if wo.sales_order:
            b_obj = getattr(wo.sales_order, 'customer', None) or getattr(wo.sales_order, 'buyer', None)
            buyer_name = getattr(b_obj, 'name', '-') if b_obj else '-'

        project_costing_rows.append({
            'wo': wo,
            'buyer': buyer_name,
            'revenue': wo_rev,
            'bom_cost': bom_cost,
            'exact_cost': exact_cost,
            'net_profit': (wo_rev - exact_cost).quantize(Decimal('0.01')),
        })
    ctx['project_costing_rows'] = project_costing_rows
    return render(request, 'accounting/income_statement.html', ctx)


@erp_access_required()
def balance_sheet_view(request):
    ctx = _build_core_financial_ctx(request, active_tab='balance_sheet')
    return render(request, 'accounting/balance_sheet.html', ctx)


@erp_access_required()
def expenses_view(request):
    ctx = _build_core_financial_ctx(request, active_tab='expenses')
    show_archived = request.GET.get('archived', '') == '1'
    qs = (
        JournalEntry.objects.select_related('work_order', 'created_by')
        .prefetch_related('lines__account')
        .filter(
            entry_type__in=['PAYMENT', 'MANUAL_EXPENSE', 'INVENTORY_LOSS', 'MANUAL_STOCK_OUT', 'VAT_TAX', 'PURCHASE_VAT'],
            is_archived=show_archived,
        )
    )
    qs = _apply_journal_filters(qs, ctx)

    entries = list(qs[:120])
    for ex in entries:
        dr_line = next((l for l in ex.lines.all() if l.debit > 0), None)
        cr_line = next((l for l in ex.lines.all() if l.credit > 0), None)
        ex.dr_account_id = dr_line.account_id if dr_line else ''
        ex.cr_account_id = cr_line.account_id if cr_line else ''

    ctx.update({
        'expense_entries': entries,
        'show_archived': show_archived,
    })
    return render(request, 'accounting/expenses.html', ctx)


@erp_access_required()
def general_ledger_view(request):
    ctx = _build_core_financial_ctx(request, active_tab='general_ledger')
    show_archived = request.GET.get('archived', '') == '1'

    raw_ids = request.GET.getlist('account_ids')
    single_id = request.GET.get('account_id', '').strip()
    if single_id and single_id.isdigit() and single_id not in raw_ids:
        raw_ids.append(single_id)
    selected_account_ids = [int(x) for x in raw_ids if str(x).isdigit()]

    journals_qs = (
        JournalEntry.objects.select_related('work_order', 'created_by')
        .prefetch_related('lines__account')
        .filter(is_archived=show_archived)
    )
    journals_qs = _apply_journal_filters(journals_qs, ctx)
    if selected_account_ids:
        journals_qs = journals_qs.filter(lines__account_id__in=selected_account_ids).distinct()

    journals = list(journals_qs[:120])
    for je in journals:
        dr_line = next((l for l in je.lines.all() if l.debit > 0), None)
        cr_line = next((l for l in je.lines.all() if l.credit > 0), None)
        je.dr_account_id = dr_line.account_id if dr_line else ''
        je.cr_account_id = cr_line.account_id if cr_line else ''

    selected_accounts = list(Account.objects.filter(id__in=selected_account_ids).order_by('code')) if selected_account_ids else []
    selected_ledger_account = selected_accounts[0] if len(selected_accounts) == 1 else None
    ledger_lines = []

    if selected_accounts:
        raw_lines = (
            JournalLine.objects.select_related('journal', 'account')
            .filter(account_id__in=selected_account_ids, journal__is_posted=True, journal__is_archived=False)
            .order_by('journal__entry_date', 'id')
        )
        if ctx['start_date_obj']:
            raw_lines = raw_lines.filter(journal__entry_date__gte=ctx['start_date_obj'])
        if ctx['end_date_obj']:
            raw_lines = raw_lines.filter(journal__entry_date__lte=ctx['end_date_obj'])
        if ctx['wo_filter']:
            raw_lines = raw_lines.filter(journal__work_order_id=ctx['wo_filter'])
        if ctx['selected_entry_type']:
            raw_lines = raw_lines.filter(journal__entry_type=ctx['selected_entry_type'])
        if ctx['search_q']:
            raw_lines = raw_lines.filter(
                Q(journal__voucher_no__icontains=ctx['search_q'])
                | Q(journal__narration__icontains=ctx['search_q'])
                | Q(line_note__icontains=ctx['search_q'])
            )

        has_sub = any([ctx['start_date_obj'], ctx['wo_filter'], ctx['supplier_filter'], ctx['buyer_filter']])
        running_by_acc = {
            acc.id: (Decimal('0.00') if has_sub else acc.opening_balance)
            for acc in selected_accounts
        }
        for ln in raw_lines:
            acc = ln.account
            cur_bal = running_by_acc.get(acc.id, Decimal('0.00'))
            cur_bal += (ln.debit - ln.credit) if acc.normal_side == 'DEBIT' else (ln.credit - ln.debit)
            running_by_acc[acc.id] = cur_bal
            ln.running_balance = cur_bal.quantize(Decimal('0.01'))
            ledger_lines.append(ln)

    ctx.update({
        'journals': journals,
        'selected_account_ids': selected_account_ids,
        'selected_accounts': selected_accounts,
        'selected_ledger_account': selected_ledger_account,
        'ledger_lines': ledger_lines,
        'show_archived': show_archived,
    })
    return render(request, 'accounting/general_ledger.html', ctx)


@erp_access_required()
def party_ledger_view(request):
    ctx = _build_core_financial_ctx(request, active_tab='party_ledger')
    ctx['buyer_party_list'] = _get_buyer_party_summary(ctx['buyer_filter'], ctx['search_q'])
    return render(request, 'accounting/party_ledger.html', ctx)


@erp_access_required()
def chart_of_accounts_view(request):
    ctx = _build_core_financial_ctx(request, active_tab='chart_of_accounts')
    show_archived = request.GET.get('archived', '') == '1'
    selected_type = request.GET.get('type', 'ALL').strip().upper()

    base_qs = Account.objects.filter(is_active=not show_archived).order_by('code', 'name')
    if ctx['search_q']:
        base_qs = base_qs.filter(Q(code__icontains=ctx['search_q']) | Q(name__icontains=ctx['search_q']))

    counts = {
        'ALL': base_qs.count(),
        'ASSET': base_qs.filter(account_type='ASSET').count(),
        'LIABILITY': base_qs.filter(account_type='LIABILITY').count(),
        'EQUITY': base_qs.filter(account_type='EQUITY').count(),
        'INCOME': base_qs.filter(account_type='INCOME').count(),
        'EXPENSE': base_qs.filter(account_type='EXPENSE').count(),
    }
    if selected_type in ('ASSET', 'LIABILITY', 'EQUITY', 'INCOME', 'EXPENSE'):
        base_qs = base_qs.filter(account_type=selected_type)

    coa_list = []
    for acc in base_qs:
        if acc.code == '1040' and not ctx['supplier_filter'] and not ctx['buyer_filter']:
            bal = ctx['live_inventory_value']
        elif acc.code == '1060' and not any([ctx['wo_filter'], ctx['supplier_filter'], ctx['buyer_filter']]):
            bal = ctx['total_fixed_asset_nbv']
        elif acc.code == '2010' and not ctx['wo_filter'] and not ctx['buyer_filter']:
            bal = ctx['live_supplier_due']
        else:
            bal = acc.get_balance(ctx['start_date_obj'], ctx['end_date_obj'], **ctx['bal_kwargs'])
        coa_list.append({'account': acc, 'balance': bal})

    ctx.update({
        'coa_list': coa_list,
        'selected_type': selected_type,
        'counts': counts,
        'show_archived': show_archived,
        'account_types': Account.ACCOUNT_TYPE_CHOICES,
        'sub_types': Account.SUB_TYPE_CHOICES,
    })
    return render(request, 'accounting/chart_of_accounts.html', ctx)


@erp_access_required()
def asset_register_view(request):
    ctx = _build_core_financial_ctx(request, active_tab='asset_register')
    show_archived = request.GET.get('archived', '') == '1'
    fixed_assets = FixedAsset.objects.select_related('warehouse').filter(is_archived=show_archived)
    if ctx['search_q']:
        fixed_assets = fixed_assets.filter(Q(name__icontains=ctx['search_q']) | Q(asset_code__icontains=ctx['search_q']))
    ctx.update({
        'fixed_assets': fixed_assets,
        'show_archived': show_archived,
        'warehouses': Warehouse.objects.filter(is_active=True),
        'asset_categories': FixedAsset.ASSET_CATEGORY_CHOICES,
        'asset_statuses': FixedAsset.STATUS_CHOICES,
    })
    return render(request, 'accounting/asset_register.html', ctx)


@erp_access_required()
def salary_report_view(request):
    ctx = _build_core_financial_ctx(request, active_tab='salary_report')
    ctx.update(_get_filtered_salary_report(request))
    return render(request, 'accounting/salary_report.html', ctx)


# =========================================================
# 2. CREATE / EDIT / ARCHIVE-RESTORE ACTIONS
# =========================================================

@erp_access_required()
@require_POST
def voucher_save_view(request):
    voucher_id = request.POST.get('voucher_id', '').strip()
    entry_type = request.POST.get('voucher_type', 'PAYMENT').strip()
    entry_date = request.POST.get('entry_date') or timezone.localdate()
    debit_acc_id = request.POST.get('debit_account')
    credit_acc_id = request.POST.get('credit_account')
    amount = to_dec(request.POST.get('amount'), Decimal('0.00'))
    wo_id = request.POST.get('work_order') or None
    item_name = request.POST.get('item_name', '').strip()
    reference = request.POST.get('reference', '').strip()
    narration = request.POST.get('narration', '').strip()
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or reverse('accounting:general_ledger')

    if amount <= Decimal('0.00'):
        messages.error(request, 'Voucher amount must be greater than zero.')
        return redirect(next_url)

    if debit_acc_id == credit_acc_id:
        messages.error(request, 'Debit and Credit accounts cannot be the same.')
        return redirect(next_url)

    dr_acc = get_object_or_404(Account, id=debit_acc_id)
    cr_acc = get_object_or_404(Account, id=credit_acc_id)
    wo_obj = ProductionOrder.objects.filter(pk=wo_id).first() if (wo_id and str(wo_id).isdigit()) else None
    full_narration = narration or (f"{item_name} — {dr_acc.name}" if item_name else f"{dr_acc.name} to {cr_acc.name}")

    with transaction.atomic():
        if voucher_id.isdigit():
            je = get_object_or_404(JournalEntry, pk=int(voucher_id))
            if je.is_auto_synced:
                messages.error(request, f'Auto-Synced voucher #{je.voucher_no} cannot be edited.')
                return redirect(next_url)
            je.entry_date = entry_date
            je.entry_type = entry_type
            je.item_name = item_name
            je.work_order = wo_obj
            je.reference_no = reference
            je.narration = full_narration
            je.total_debit = amount
            je.total_credit = amount
            je.save()
            je.lines.all().delete()
            JournalLine.objects.create(journal=je, account=dr_acc, debit=amount, credit=Decimal('0.00'), line_note=full_narration[:250])
            JournalLine.objects.create(journal=je, account=cr_acc, debit=Decimal('0.00'), credit=amount, line_note=full_narration[:250])
            log_audit(request.user, 'UPDATE', 'JournalEntry', je.id, f'{je.voucher_no} (৳{amount})')
            messages.success(request, f'Voucher #{je.voucher_no} updated successfully!')
        else:
            je = JournalEntry.objects.create(
                entry_date=entry_date,
                entry_type=entry_type,
                item_name=item_name,
                work_order=wo_obj,
                reference_no=reference,
                narration=full_narration,
                total_debit=amount,
                total_credit=amount,
                is_posted=True,
                is_archived=False,
                created_by=request.user,
            )
            JournalLine.objects.create(journal=je, account=dr_acc, debit=amount, credit=Decimal('0.00'), line_note=full_narration[:250])
            JournalLine.objects.create(journal=je, account=cr_acc, debit=Decimal('0.00'), credit=amount, line_note=full_narration[:250])
            log_audit(request.user, 'CREATE', 'JournalEntry', je.id, f'{je.voucher_no} (৳{amount})')
            messages.success(request, f'Entry #{je.voucher_no} (৳{amount}) posted successfully!')

    return redirect(next_url)


@erp_access_required()
@require_POST
def voucher_archive_toggle_view(request, pk):
    je = get_object_or_404(JournalEntry, pk=pk)
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or reverse('accounting:general_ledger')
    if je.is_auto_synced:
        messages.error(request, f'Auto-Synced voucher #{je.voucher_no} cannot be archived.')
        return redirect(next_url)

    je.is_archived = not je.is_archived
    je.is_posted = not je.is_archived
    je.save(update_fields=['is_archived', 'is_posted'])
    action_lbl = 'Archived' if je.is_archived else 'Restored'
    log_audit(request.user, 'ARCHIVE' if je.is_archived else 'RESTORE', 'JournalEntry', je.id, je.voucher_no)
    messages.success(request, f'Voucher #{je.voucher_no} {action_lbl.lower()}.')
    return redirect(next_url)


@erp_access_required()
@require_POST
def inventory_loss_create_view(request):
    ensure_default_chart_of_accounts()
    entry_date = request.POST.get('entry_date') or timezone.localdate()
    item_name = request.POST.get('item_name', '').strip() or 'Damaged / Spoiled Inventory'
    amount = to_dec(request.POST.get('amount'), Decimal('0.00'))
    reason = request.POST.get('reason', 'Damaged / Spoiled').strip()
    wo_id = request.POST.get('work_order') or None
    note = request.POST.get('note', '').strip()
    next_url = request.POST.get('next') or reverse('accounting:expenses')

    if amount <= Decimal('0.00'):
        messages.error(request, 'Deduction amount must be greater than zero.')
        return redirect(next_url)

    acc_loss = Account.objects.filter(code='5080').first()
    acc_inv = Account.objects.filter(code='1040').first()
    if not acc_loss or not acc_inv:
        messages.error(request, 'Default Inventory (1040) or Damage Loss (5080) account head is missing.')
        return redirect(next_url)

    wo_obj = ProductionOrder.objects.filter(pk=wo_id).first() if (wo_id and str(wo_id).isdigit()) else None
    narration_txt = f"Manual Inventory Write-Off: {item_name} ({reason})" + (f" — {note}" if note else '')

    with transaction.atomic():
        je = JournalEntry.objects.create(
            entry_date=entry_date,
            entry_type='INVENTORY_LOSS',
            item_name=item_name,
            work_order=wo_obj,
            reference_no=f"Loss: {reason}",
            narration=narration_txt,
            total_debit=amount,
            total_credit=amount,
            is_posted=True,
            is_archived=False,
            created_by=request.user,
        )
        JournalLine.objects.create(journal=je, account=acc_loss, debit=amount, credit=Decimal('0.00'), line_note=narration_txt[:250])
        JournalLine.objects.create(journal=je, account=acc_inv, debit=Decimal('0.00'), credit=amount, line_note=f'Inventory Valuation Reduced (-৳{amount})')

    log_audit(request.user, 'INVENTORY_LOSS', 'JournalEntry', je.id, f'{je.voucher_no} (-৳{amount})')
    messages.success(request, f'Inventory Write-Off #{je.voucher_no} recorded!')
    return redirect(next_url)


@erp_access_required()
@require_POST
def vat_tax_create_view(request):
    ensure_default_chart_of_accounts()
    entry_date = request.POST.get('entry_date') or timezone.localdate()
    tax_type = request.POST.get('tax_type', 'VAT').strip()
    vat_rate = to_dec(request.POST.get('vat_rate'), Decimal('0.00'))
    base_amount = to_dec(request.POST.get('base_amount'), Decimal('0.00'))
    tax_amount_input = to_dec(request.POST.get('tax_amount'), Decimal('0.00'))
    payment_mode = request.POST.get('payment_mode', 'PAYABLE').strip()
    mushak_ref = request.POST.get('mushak_ref', '').strip()
    note = request.POST.get('note', '').strip()
    next_url = request.POST.get('next') or reverse('accounting:expenses')

    if tax_amount_input > Decimal('0.00'):
        final_tax = tax_amount_input
    elif base_amount > Decimal('0.00') and vat_rate > Decimal('0.00'):
        final_tax = (base_amount * vat_rate / Decimal('100.00')).quantize(Decimal('0.01'))
    else:
        messages.error(request, 'Please provide a valid VAT/Tax Amount or Taxable Base + Rate (%).')
        return redirect(next_url)

    acc_tax_exp = Account.objects.filter(code='5095').first()
    acc_vat_pay = Account.objects.filter(code='2040').first()
    acc_ait_pay = Account.objects.filter(code='2050').first()
    acc_cash = Account.objects.filter(code='1010').first()
    acc_bank = Account.objects.filter(code='1020').first()
    acc_wallet = Account.objects.filter(code='1030').first()

    if payment_mode == 'CASH':
        cr_acc, mode_lbl = acc_cash, 'Paid via Cash'
    elif payment_mode == 'BANK':
        cr_acc, mode_lbl = acc_bank, 'Paid via Bank Treasury Challan'
    elif payment_mode == 'WALLET':
        cr_acc, mode_lbl = acc_wallet, 'Paid via Mobile Wallet'
    else:
        cr_acc = acc_vat_pay if tax_type == 'VAT' else acc_ait_pay
        mode_lbl = 'Accrued (NBR Payable)'

    label_title = f"Bangladesh VAT ({vat_rate}%)" if tax_type == 'VAT' else 'Bangladesh AIT / Income Tax'
    narration_txt = f"{label_title} — {mode_lbl}" + (f" | {note}" if note else '')

    with transaction.atomic():
        je = JournalEntry.objects.create(
            entry_date=entry_date,
            entry_type='VAT_TAX',
            item_name=label_title,
            reference_no=mushak_ref or 'NBR Mushak/Challan',
            narration=narration_txt,
            total_debit=final_tax,
            total_credit=final_tax,
            is_posted=True,
            is_archived=False,
            created_by=request.user,
        )
        JournalLine.objects.create(journal=je, account=acc_tax_exp, debit=final_tax, credit=Decimal('0.00'), line_note=narration_txt[:250])
        JournalLine.objects.create(journal=je, account=cr_acc, debit=Decimal('0.00'), credit=final_tax, line_note=narration_txt[:250])

    log_audit(request.user, 'VAT_TAX', 'JournalEntry', je.id, f'{je.voucher_no} (৳{final_tax})')
    messages.success(request, f'{label_title} entry #{je.voucher_no} (৳{final_tax}) posted!')
    return redirect(next_url)


@erp_access_required()
@require_POST
def account_save_view(request):
    acc_id = request.POST.get('account_id', '').strip()
    code = request.POST.get('code', '').strip().upper()
    name = request.POST.get('name', '').strip()
    account_type = request.POST.get('account_type', 'EXPENSE').strip()
    sub_type = request.POST.get('sub_type', 'OPERATING_EXPENSE').strip()
    opening_balance = to_dec(request.POST.get('opening_balance'), Decimal('0.00'))
    description = request.POST.get('description', '').strip()
    next_url = request.POST.get('next') or reverse('accounting:chart_of_accounts')

    if not code or not name:
        messages.error(request, 'Account Code and Account Name are required.')
        return redirect(next_url)

    if acc_id.isdigit():
        acc = get_object_or_404(Account, id=int(acc_id))
        if Account.objects.filter(code__iexact=code).exclude(id=acc.id).exists():
            messages.error(request, f"Account code '{code}' is already in use.")
            return redirect(next_url)
        acc.code = code
        acc.name = name
        acc.account_type = account_type
        acc.sub_type = sub_type
        acc.opening_balance = opening_balance
        acc.description = description
        acc.save()
        log_audit(request.user, 'UPDATE', 'Account', acc.id, f'[{acc.code}] {acc.name}')
        messages.success(request, f"Account '[{acc.code}] {acc.name}' updated.")
    else:
        if Account.objects.filter(code__iexact=code).exists():
            messages.error(request, f"Account code '{code}' already exists.")
        else:
            acc = Account.objects.create(
                code=code, name=name, account_type=account_type, sub_type=sub_type,
                opening_balance=opening_balance, description=description, is_active=True,
            )
            log_audit(request.user, 'CREATE', 'Account', acc.id, f'[{code}] {name}')
            messages.success(request, f"New Account '[{code}] {name}' created.")
    return redirect(next_url)


@erp_access_required()
@require_POST
def account_archive_toggle_view(request, pk):
    acc = get_object_or_404(Account, pk=pk)
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or reverse('accounting:chart_of_accounts')
    if acc.is_system and acc.is_active:
        messages.error(request, f"Default system account '[{acc.code}] {acc.name}' cannot be archived.")
        return redirect(next_url)
    acc.is_active = not acc.is_active
    acc.save(update_fields=['is_active'])
    lbl = 'Restored' if acc.is_active else 'Archived'
    log_audit(request.user, 'RESTORE' if acc.is_active else 'ARCHIVE', 'Account', acc.id, f'[{acc.code}] {acc.name}')
    messages.success(request, f"Account '[{acc.code}] {acc.name}' {lbl.lower()}.")
    return redirect(next_url)


@erp_access_required()
@require_POST
def asset_save_view(request):
    asset_id = request.POST.get('asset_id', '').strip()
    name = request.POST.get('name', '').strip()
    category = request.POST.get('category', 'MACHINERY').strip()
    wh_id = request.POST.get('warehouse') or None
    purchase_date = request.POST.get('purchase_date') or timezone.localdate()
    purchase_cost = to_dec(request.POST.get('purchase_cost'), Decimal('0.00'))
    salvage_value = to_dec(request.POST.get('salvage_value'), Decimal('0.00'))
    useful_life = int(request.POST.get('useful_life_years', 5) or 5)
    serial_or_model = request.POST.get('serial_or_model', '').strip()
    status = request.POST.get('status', 'ACTIVE').strip()
    remarks = request.POST.get('note', '').strip()

    if asset_id.isdigit():
        fa = get_object_or_404(FixedAsset, id=int(asset_id))
        fa.name = name
        fa.category = category
        fa.warehouse_id = int(wh_id) if (wh_id and str(wh_id).isdigit()) else None
        fa.purchase_date = purchase_date
        fa.purchase_cost = purchase_cost
        fa.salvage_value = salvage_value
        fa.useful_life_years = useful_life
        fa.serial_or_model = serial_or_model
        fa.status = status
        fa.remarks = remarks
        fa.save()
        log_audit(request.user, 'UPDATE', 'FixedAsset', fa.id, fa.asset_code)
        messages.success(request, f"Fixed Asset '{fa.name}' updated.")
    else:
        fa = FixedAsset.objects.create(
            name=name, category=category,
            warehouse_id=int(wh_id) if (wh_id and str(wh_id).isdigit()) else None,
            purchase_date=purchase_date, purchase_cost=purchase_cost, salvage_value=salvage_value,
            useful_life_years=useful_life, serial_or_model=serial_or_model, status=status, remarks=remarks,
            is_archived=False,
        )
        log_audit(request.user, 'CREATE', 'FixedAsset', fa.id, fa.asset_code)
        messages.success(request, f"Fixed Asset '{name}' added!")
    return redirect('accounting:asset_register')


@erp_access_required()
@require_POST
def asset_archive_toggle_view(request, pk):
    fa = get_object_or_404(FixedAsset, pk=pk)
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or reverse('accounting:asset_register')
    fa.is_archived = not fa.is_archived
    fa.save(update_fields=['is_archived'])
    lbl = 'Archived' if fa.is_archived else 'Restored'
    log_audit(request.user, 'ARCHIVE' if fa.is_archived else 'RESTORE', 'FixedAsset', fa.id, fa.asset_code)
    messages.success(request, f"Fixed Asset '{fa.name}' {lbl.lower()}.")
    return redirect(next_url)


# =========================================================
# 3. EXPORT & IMPORT (USES core.excel_utils)
# =========================================================

@erp_access_required()
def accounting_export_view(request):
    ctx = _build_core_financial_ctx(request)
    tab = request.GET.get('tab', 'income_statement').strip()
    fmt = request.GET.get('format', 'xlsx').strip().lower()
    ledger_account_id = request.GET.get('account_id', '').strip()

    headers = []
    rows = []
    accounts = ctx['accounts']
    fixed_assets = FixedAsset.objects.select_related('warehouse').filter(is_archived=False)

    if tab == 'income_statement':
        headers = ['Section', 'Account Code', 'Account Name', 'Amount (BDT)']
        for item in ctx['revenue_accounts']:
            rows.append(['Operating Revenue', item['account'].code, item['account'].name, float(item['amount'])])
        for item in ctx['cogs_accounts']:
            rows.append(['Cost of Goods Sold', item['account'].code, item['account'].name, float(item['amount'])])
        for item in ctx['operating_expenses']:
            rows.append(['Operating Expenses', item['account'].code, item['account'].name, float(item['amount'])])

    elif tab == 'balance_sheet':
        headers = ['Section', 'Account Code', 'Account Name', 'Balance (BDT)']
        for item in ctx['bs_assets']:
            rows.append(['Asset', item['account'].code, item['account'].name, float(item['amount'])])
        for item in ctx['bs_liabilities']:
            rows.append(['Liability', item['account'].code, item['account'].name, float(item['amount'])])
        for item in ctx['bs_equity']:
            rows.append(['Equity', item['account'].code, item['account'].name, float(item['amount'])])

    elif tab == 'expenses':
        headers = ['Date', 'Voucher No', 'Type', 'Item / Expense Name', 'Work Order', 'Reference', 'Amount (BDT)', 'Narration']
        qs = JournalEntry.objects.select_related('work_order').filter(
            is_posted=True, is_archived=False,
            entry_type__in=['PAYMENT', 'MANUAL_EXPENSE', 'INVENTORY_LOSS', 'MANUAL_STOCK_OUT', 'VAT_TAX', 'PURCHASE_VAT'],
        )
        qs = _apply_journal_filters(qs, ctx)
        for je in qs[:1000]:
            rows.append([
                je.entry_date.strftime('%Y-%m-%d'), je.voucher_no, je.get_entry_type_display(),
                je.item_name or 'General Expense', je.work_order.reference_id if je.work_order else '',
                je.reference_no or '', float(je.total_debit), je.narration or '',
            ])

    elif tab == 'party_ledger':
        headers = ['Party Type', 'Name', 'Phone / Contact', 'Total Purchased / Billed (BDT)', 'Paid (BDT)', 'Due (BDT)']
        for sup in ctx['suppliers']:
            rows.append(['Supplier', sup['name'], sup['phone'], float(sup['purchased']), float(sup['paid']), float(sup['due'])])
        for buyer in _get_buyer_party_summary(ctx['buyer_filter'], ctx['search_q']):
            rows.append(['Buyer', buyer['name'], buyer['phone'], float(buyer['total_billed']), '-', '-'])

    elif tab == 'chart_of_accounts':
        headers = ['Code', 'Account Head Name', 'Primary Pillar', 'Sub-Classification', 'Normal Side', 'Opening Balance', 'Current Balance (BDT)']
        for acc in accounts:
            bal = acc.get_balance(ctx['start_date_obj'], ctx['end_date_obj'], **ctx['bal_kwargs'])
            rows.append([acc.code, acc.name, acc.get_account_type_display(), acc.get_sub_type_display(), acc.normal_side, float(acc.opening_balance), float(bal)])

    elif tab == 'asset_register':
        headers = ['Asset Code', 'Asset Name', 'Category', 'Purchase Date', 'Cost (BDT)', 'Life (Yrs)', 'Annual Dep.', 'Net Book Value (BDT)', 'Status']
        for fa in fixed_assets:
            rows.append([
                fa.asset_code, fa.name, fa.get_category_display(),
                fa.purchase_date.strftime('%Y-%m-%d'), float(fa.purchase_cost), fa.useful_life_years,
                float(fa.annual_depreciation), float(fa.net_book_value), fa.get_status_display(),
            ])

    elif tab == 'salary_report':
        sal_ctx = _get_filtered_salary_report(request)
        headers = ['Month', 'Employee ID', 'Name', 'Department', 'Grade', 'Present Days', 'Basic', 'Allowances', 'OT', 'Incentive', 'Gross', 'Deductions', 'Net Salary (BDT)', 'Status']
        for r in sal_ctx['salary_records']:
            rows.append([
                r.payroll_month, r.employee.employee_id, r.employee.full_name,
                r.employee.department.name, r.employee.grade.code if r.employee.grade else 'Custom',
                r.present_days, float(r.basic_salary), float(r.allowances), float(r.ot_amount),
                float(r.incentive_amount), float(r.gross_salary), float(r.total_deduction_calc),
                float(r.net_salary), r.display_status,
            ])
    else:
        headers = ['Date', 'Voucher No', 'Type', 'Work Order', 'Account Code', 'Account Name', 'Debit (BDT)', 'Credit (BDT)', 'Reference', 'Narration']
        qs = JournalLine.objects.select_related('journal', 'journal__work_order', 'account').filter(
            journal__is_posted=True, journal__is_archived=False
        )
        if ctx['start_date_obj']:
            qs = qs.filter(journal__entry_date__gte=ctx['start_date_obj'])
        if ctx['end_date_obj']:
            qs = qs.filter(journal__entry_date__lte=ctx['end_date_obj'])
        if ctx['wo_filter']:
            qs = qs.filter(journal__work_order_id=ctx['wo_filter'])
        if ledger_account_id.isdigit():
            qs = qs.filter(account_id=int(ledger_account_id))
        for ln in qs[:1500]:
            rows.append([
                ln.journal.entry_date.strftime('%Y-%m-%d'), ln.journal.voucher_no, ln.journal.get_entry_type_display(),
                ln.journal.work_order.reference_id if ln.journal.work_order else '',
                ln.account.code, ln.account.name, float(ln.debit), float(ln.credit),
                ln.journal.reference_no or '', ln.line_note or ln.journal.narration or '',
            ])

    if fmt == 'csv':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="BSK_Accounting_{tab}.csv"'
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow(headers)
        writer.writerows(rows)
        return response

    return export_queryset_to_excel_csv(f'BSK_Accounting_{tab}', headers, rows)


@erp_access_required()
@require_POST
def import_accounts_view(request):
    next_url = request.POST.get('next') or reverse('accounting:chart_of_accounts')
    upload = request.FILES.get('import_file')
    if not upload:
        messages.error(request, 'Please select an Excel (.xlsx) or CSV file to import.')
        return redirect(next_url)

    fname = upload.name.lower()
    raw_rows = []
    try:
        if fname.endswith('.csv'):
            raw_rows = list(csv.reader(io.StringIO(upload.read().decode('utf-8-sig'))))
        elif fname.endswith('.xlsx'):
            wb = openpyxl.load_workbook(upload, data_only=True)
            raw_rows = [list(row) for row in wb.active.iter_rows(values_only=True)]
        else:
            messages.error(request, 'Only .xlsx and .csv files are supported.')
            return redirect(next_url)
    except Exception:
        messages.error(request, 'Failed to read uploaded file.')
        return redirect(next_url)

    valid_types = {c[0] for c in Account.ACCOUNT_TYPE_CHOICES}
    valid_subs = {c[0] for c in Account.SUB_TYPE_CHOICES}
    imported_count = 0

    for idx, row in enumerate(raw_rows):
        if idx == 0 or not row or len(row) < 2:
            continue
        code = str(row[0] or '').strip().upper()
        name = str(row[1] or '').strip()
        if not code or not name:
            continue
        acc_type = str(row[2] or 'EXPENSE').strip().upper() if len(row) > 2 else 'EXPENSE'
        if acc_type == 'REVENUE':
            acc_type = 'INCOME'
        if acc_type not in valid_types:
            acc_type = 'EXPENSE'
        sub_type = str(row[3] or 'OTHER').strip().upper() if len(row) > 3 else 'OTHER'
        if sub_type not in valid_subs:
            sub_type = 'OTHER'
        open_bal = to_dec(row[4] if len(row) > 4 else '0.00', Decimal('0.00'))

        Account.objects.update_or_create(
            code=code,
            defaults={'name': name, 'account_type': acc_type, 'sub_type': sub_type, 'opening_balance': open_bal, 'is_active': True},
        )
        imported_count += 1

    log_audit(request.user, 'IMPORT', 'Account', 0, f'Imported {imported_count} accounts')
    messages.success(request, f'Successfully imported {imported_count} accounting code(s)!')
    return redirect(next_url)