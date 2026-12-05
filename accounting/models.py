"""
Accounting, Costing, BD VAT/Tax & Fixed Asset Models for BSK Bag Manufacturing ERP:
- Account (5 Standard Pillars + Full Category/Sub-Category + Advanced Filtered get_balance)
- JournalEntry & JournalLine (Double-Entry with ProductionOrder / Party + Archive Support)
- FixedAsset (Depreciation & Net Book Value Calculator + Archive Support)
- BankReconciliation, OverheadAllocation, VATRecord
- Default COA Seeder & Crash-Proof ERP Auto-Sync Engine
"""

import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from django.apps import apps
from django.conf import settings
from django.db import models, transaction
from django.db.models import Sum
from django.utils import timezone


def to_dec(val, default=Decimal('0.00')):
    """Safely convert any numeric input to 2-decimal Decimal."""
    try:
        if val is None or str(val).strip() == '':
            return default
        return Decimal(str(val).strip()).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return default


def _generate_acc_code(model_cls, field_name, prefix):
    """Generate sequential yearly code like OVH-2026-001 or VAT-2026-001."""
    year = timezone.localdate().year
    full_prefix = f"{prefix}-{year}-"
    last_obj = (
        model_cls.objects.filter(**{f"{field_name}__startswith": full_prefix})
        .order_by(f"-{field_name}")
        .first()
    )
    if last_obj:
        last_val = getattr(last_obj, field_name)
        try:
            next_num = int(last_val.split('-')[-1]) + 1
        except (ValueError, IndexError):
            next_num = 1
    else:
        next_num = 1
    return f"{full_prefix}{next_num:03d}"


def safe_get_model(app_label, model_names):
    """Safely resolve a model from an installed ERP app without raising LookupError."""
    if isinstance(model_names, str):
        model_names = [model_names]
    for name in model_names:
        try:
            return apps.get_model(app_label, name)
        except LookupError:
            continue
    return None


# =========================================================
# 1. CHART OF ACCOUNTS (5 Standard Pillars + BD VAT/Tax)
# =========================================================

class Account(models.Model):
    """Hierarchical Chart of Accounts with Full Category & Sub-Classification Names."""

    ACCOUNT_TYPE_CHOICES = [
        ('ASSET', '1000 — Asset'),
        ('LIABILITY', '2000 — Liability'),
        ('EQUITY', '3000 — Owner Equity'),
        ('INCOME', '4000 — Revenue / Income'),
        ('EXPENSE', '5000 — Expense / Cost'),
    ]

    SUB_TYPE_CHOICES = [
        ('CASH_BANK', 'Cash / Bank / Mobile Wallet'),
        ('INVENTORY', 'Inventory Stock Asset'),
        ('RECEIVABLE', 'Accounts Receivable (Buyer Due)'),
        ('FIXED_ASSET', 'Fixed Asset (Machinery / Equipment / Vehicle)'),
        ('PAYABLE', 'Accounts Payable (Supplier Due)'),
        ('CUSTOMER_ADVANCE', 'Buyer Advance / Master LC Deposit'),
        ('TAX', 'Bangladesh VAT / VDS / TDS / NBR Tax'),
        ('CAPITAL', 'Owner Capital / Drawings'),
        ('SALES', 'Export & Local Sales Revenue'),
        ('COGS', 'Cost of Goods Sold (Raw Material & Landed Cost)'),
        ('OPERATING_EXPENSE', 'Operating Expense (Rent, Salary, Utility, Overhead)'),
        ('OTHER', 'General / Other'),
    ]

    NORMAL_SIDE_CHOICES = [
        ('DEBIT', 'Debit'),
        ('CREDIT', 'Credit'),
    ]

    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=180)
    account_type = models.CharField(max_length=20, choices=ACCOUNT_TYPE_CHOICES)
    sub_type = models.CharField(max_length=25, choices=SUB_TYPE_CHOICES, default='OTHER')
    category_name = models.CharField(max_length=150, blank=True)
    sub_category_name = models.CharField(max_length=150, blank=True)
    normal_side = models.CharField(max_length=10, choices=NORMAL_SIDE_CHOICES, default='DEBIT')
    parent = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True, related_name='sub_accounts'
    )
    opening_balance = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    is_system = models.BooleanField(default=False, help_text='System default accounts cannot be archived')
    is_active = models.BooleanField(default=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['code', 'name']

    def save(self, *args, **kwargs):
        self.normal_side = 'DEBIT' if self.account_type in ('ASSET', 'EXPENSE') else 'CREDIT'
        if not self.category_name:
            self.category_name = dict(self.ACCOUNT_TYPE_CHOICES).get(self.account_type, self.account_type)
        if not self.sub_category_name:
            self.sub_category_name = dict(self.SUB_TYPE_CHOICES).get(self.sub_type, self.sub_type)
        super().save(*args, **kwargs)

    def get_balance(
        self,
        start_date=None,
        end_date=None,
        work_order_id=None,
        party_type=None,
        party_id=None,
        entry_type=None,
    ):
        """Calculate account balance with optional Date, Work Order, Party & Entry Type filters."""
        qs = self.journal_lines.filter(journal__is_posted=True, journal__is_archived=False)
        if start_date:
            qs = qs.filter(journal__entry_date__gte=start_date)
        if end_date:
            qs = qs.filter(journal__entry_date__lte=end_date)
        if work_order_id:
            qs = qs.filter(journal__work_order_id=work_order_id)
        if party_type:
            qs = qs.filter(journal__party_type=party_type)
        if party_id:
            qs = qs.filter(journal__party_id=party_id)
        if entry_type:
            qs = qs.filter(journal__entry_type=entry_type)

        agg = qs.aggregate(dr=Sum('debit'), cr=Sum('credit'))
        dr = agg['dr'] or Decimal('0.00')
        cr = agg['cr'] or Decimal('0.00')
        has_sub_filter = any([start_date, work_order_id, party_type, party_id, entry_type])
        open_bal = Decimal('0.00') if has_sub_filter else self.opening_balance

        if self.normal_side == 'DEBIT':
            return (open_bal + dr - cr).quantize(Decimal('0.01'))
        return (open_bal + cr - dr).quantize(Decimal('0.01'))

    def __str__(self):
        return f"[{self.code}] {self.name}"

    @classmethod
    def ensure_default_coa(cls):
        return ensure_default_chart_of_accounts()


# =========================================================
# 2. GENERAL JOURNAL & VOUCHER LEDGER (Double-Entry)
# =========================================================

class JournalEntry(models.Model):
    """Double-Entry Journal Voucher Header (Manual & Auto-Synced)."""

    ENTRY_TYPE_CHOICES = [
        ('SALES', 'Sales Invoice (Order / Shipment)'),
        ('PURCHASE', 'Supplier Purchase (PO / GRN)'),
        ('PAYMENT', 'Expense / Item Purchase Voucher'),
        ('RECEIPT', 'Money Receipt / Capital Inflow'),
        ('CONTRA', 'Contra (Cash / Bank Transfer)'),
        ('INVENTORY_LOSS', 'Inventory Damage / Spoilage Deduction'),
        ('VAT_TAX', 'Bangladesh VAT / Tax (NBR) Entry'),
        ('GENERAL', 'Manual Journal / Adjustment'),
        ('OVERHEAD', 'Auto: Overhead Allocation'),
        ('PAYROLL', 'Auto: Payroll Posting'),
        ('MANUAL_STOCK_OUT', 'Auto: Manual Stock Out'),
        ('LANDED_COST', 'Auto: Landed Cost'),
        ('PURCHASE_VAT', 'Auto: Purchase VAT / TDS'),
        ('SALES_INVOICE', 'Auto: Sales Invoice'),
        ('MANUAL_EXPENSE', 'Manual Expense'),
        ('MANUAL_INCOME', 'Manual Income'),
    ]

    PARTY_TYPE_CHOICES = [
        ('SUPPLIER', 'Supplier / Vendor'),
        ('BUYER', 'Buyer / Customer'),
        ('OTHER', 'Other'),
    ]

    voucher_no = models.CharField(max_length=50, unique=True, blank=True)
    entry_date = models.DateField(default=timezone.localdate)
    entry_type = models.CharField(max_length=25, choices=ENTRY_TYPE_CHOICES, default='GENERAL')
    item_name = models.CharField(max_length=180, blank=True, default='')
    work_order = models.ForeignKey(
        'manufacturing.ProductionOrder',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='journal_entries',
    )
    party_type = models.CharField(max_length=20, choices=PARTY_TYPE_CHOICES, blank=True, db_index=True)
    party_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    party_name = models.CharField(max_length=150, blank=True)
    source_model = models.CharField(max_length=60, blank=True, db_index=True)
    source_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    reference_no = models.CharField(max_length=120, blank=True)
    narration = models.TextField(blank=True)
    total_debit = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    total_credit = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    is_posted = models.BooleanField(default=True)
    is_auto_synced = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_vouchers'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-entry_date', '-id']

    def recalculate_totals(self):
        agg = self.lines.aggregate(dr=Sum('debit'), cr=Sum('credit'))
        self.total_debit = (agg['dr'] or Decimal('0.00')).quantize(Decimal('0.01'))
        self.total_credit = (agg['cr'] or Decimal('0.00')).quantize(Decimal('0.01'))
        JournalEntry.objects.filter(pk=self.pk).update(
            total_debit=self.total_debit,
            total_credit=self.total_credit,
        )

    def save(self, *args, **kwargs):
        if not self.voucher_no:
            prefix_map = {
                'INVENTORY_LOSS': 'INV',
                'VAT_TAX': 'TAX',
                'SALES': 'SAL',
                'PURCHASE': 'PUR',
                'PAYMENT': 'PAY',
                'RECEIPT': 'REC',
                'CONTRA': 'CNT',
            }
            prefix = prefix_map.get(self.entry_type, 'JV')
            dt_str = datetime.now().strftime('%y%m%d')
            self.voucher_no = f"{prefix}-{dt_str}-{uuid.uuid4().hex[:4].upper()}"
        if self.source_model or self.entry_type in (
            'SALES_INVOICE', 'PURCHASE_VAT', 'LANDED_COST', 'MANUAL_STOCK_OUT', 'OVERHEAD', 'PAYROLL'
        ):
            self.is_auto_synced = True
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.voucher_no} ({self.entry_date})"


class JournalLine(models.Model):
    """Double-Entry Debit / Credit Lines."""

    journal = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name='lines')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='journal_lines')
    debit = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    credit = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    line_note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-debit', 'id']

    def __str__(self):
        return f"{self.journal.voucher_no} | {self.account.code} Dr:{self.debit} Cr:{self.credit}"


# =========================================================
# 3. FIXED ASSET REGISTER & DEPRECIATION CALCULATOR
# =========================================================

class FixedAsset(models.Model):
    """Fixed Asset Register (Sewing Machines, Cutting Tables, Generators, Computers, Vehicles)."""

    ASSET_CATEGORY_CHOICES = [
        ('MACHINERY', 'Factory Sewing & Cutting Machinery'),
        ('EQUIPMENT', 'Warehouse Equipment / Generator / Utility'),
        ('VEHICLE', 'Delivery Van / Transport Vehicle'),
        ('IT', 'Computer / POS / Printer / Electronics'),
        ('FURNITURE', 'Rack / Shelf / Office Furniture'),
        ('OTHER', 'Other Fixed Asset'),
    ]

    STATUS_CHOICES = [
        ('ACTIVE', 'Active / In Use'),
        ('MAINTENANCE', 'Under Maintenance'),
        ('DISPOSED', 'Disposed / Sold'),
    ]

    asset_code = models.CharField(max_length=40, unique=True, blank=True)
    name = models.CharField(max_length=200)
    category = models.CharField(max_length=100, choices=ASSET_CATEGORY_CHOICES, default='MACHINERY')
    warehouse = models.ForeignKey(
        'inventory.Warehouse', on_delete=models.SET_NULL, null=True, blank=True, related_name='fixed_assets'
    )
    purchase_date = models.DateField(default=timezone.localdate)
    purchase_cost = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    salvage_value = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    useful_life_years = models.PositiveIntegerField(default=5)
    depreciation_rate_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('10.00'))
    accumulated_depreciation = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    book_value = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    serial_or_model = models.CharField(max_length=100, blank=True)
    location = models.CharField(max_length=150, default='Main Factory Floor')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ACTIVE')
    remarks = models.TextField(blank=True)
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-purchase_date', '-id']

    @property
    def depreciable_base(self):
        return max(Decimal(self.purchase_cost) - Decimal(self.salvage_value or 0), Decimal('0.00'))

    @property
    def annual_depreciation(self):
        if self.useful_life_years and self.useful_life_years > 0:
            return (self.depreciable_base / Decimal(str(self.useful_life_years))).quantize(Decimal('0.01'))
        if self.depreciation_rate_pct and self.depreciation_rate_pct > 0:
            return (Decimal(self.purchase_cost) * Decimal(self.depreciation_rate_pct) / Decimal('100.00')).quantize(Decimal('0.01'))
        return Decimal('0.00')

    @property
    def monthly_depreciation(self):
        return (self.annual_depreciation / Decimal('12.00')).quantize(Decimal('0.01'))

    @property
    def calc_accumulated_depreciation(self):
        today = timezone.localdate()
        if not self.purchase_date or self.purchase_date >= today:
            return Decimal(self.accumulated_depreciation or 0).quantize(Decimal('0.01'))
        days_used = (today - self.purchase_date).days
        years_used = Decimal(str(days_used)) / Decimal('365.25')
        acc = (self.annual_depreciation * years_used).quantize(Decimal('0.01'))
        return min(max(acc, Decimal(self.accumulated_depreciation or 0)), self.depreciable_base)

    @property
    def net_book_value(self):
        return max(
            Decimal(self.purchase_cost) - self.calc_accumulated_depreciation,
            Decimal(self.salvage_value or 0),
        ).quantize(Decimal('0.01'))

    def save(self, *args, **kwargs):
        if not self.asset_code:
            self.asset_code = f"AST-{uuid.uuid4().hex[:5].upper()}"
        self.book_value = self.net_book_value
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.asset_code} - {self.name}"


# =========================================================
# 4. SUPPORTING ERP ACCOUNTING MODELS
# =========================================================

class BankReconciliation(models.Model):
    STATUS_CHOICES = [('DRAFT', 'Draft'), ('RECONCILED', 'Reconciled')]

    rec_date = models.DateField(default=timezone.localdate)
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='reconciliations')
    statement_ref = models.CharField(max_length=80)
    book_balance = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    bank_balance = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    difference = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='DRAFT')
    remarks = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-rec_date', '-created_at']

    def save(self, *args, **kwargs):
        self.difference = (Decimal(self.bank_balance) - Decimal(self.book_balance)).quantize(Decimal('0.01'))
        if self.difference == Decimal('0.00'):
            self.status = 'RECONCILED'
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.account.name} ({self.rec_date})"


class OverheadAllocation(models.Model):
    alloc_no = models.CharField(max_length=30, unique=True, blank=True)
    month_label = models.CharField(max_length=20)
    total_overhead_bdt = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    total_bags_produced = models.PositiveIntegerField(default=0)
    cost_per_bag = models.DecimalField(max_digits=12, decimal_places=4, default=Decimal('0.0000'))
    remarks = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.alloc_no:
            self.alloc_no = _generate_acc_code(OverheadAllocation, 'alloc_no', 'OVH')
        if self.total_bags_produced > 0:
            self.cost_per_bag = (
                Decimal(self.total_overhead_bdt) / Decimal(self.total_bags_produced)
            ).quantize(Decimal('0.0001'))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.alloc_no} ({self.month_label})"


class OverheadAllocationLine(models.Model):
    allocation = models.ForeignKey(OverheadAllocation, on_delete=models.CASCADE, related_name='lines')
    work_order = models.ForeignKey('manufacturing.ProductionOrder', on_delete=models.PROTECT, related_name='overhead_lines')
    bags_produced = models.PositiveIntegerField(default=0)
    share_pct = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    allocated_amount_bdt = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))

    def __str__(self):
        return f"{self.allocation.alloc_no} -> {self.work_order.reference_id}"


class VATRecord(models.Model):
    MUSHAK_CHOICES = [
        ('6.1', 'Mushak 6.1 (Purchase Register)'),
        ('6.2', 'Mushak 6.2 (Sales Register)'),
        ('6.2.1', 'Mushak 6.2.1 (Purchase-Sales Register)'),
        ('6.3', 'Mushak 6.3 (Tax Invoice / Challan)'),
    ]
    TAX_CATEGORY_CHOICES = [
        ('EXPORT_0', 'Export Sales (0% VAT)'),
        ('LOCAL_15', 'Local Sales / Purchase (15% VAT)'),
        ('VDS', 'VAT Deducted at Source (VDS)'),
        ('TDS', 'Tax Deducted at Source (TDS)'),
    ]
    SETTLEMENT_CHOICES = [
        ('ACCRUE_PAYABLE', 'Accrue as NBR Payable (Due)'),
        ('PAID_BANK', 'Paid via Bank / Treasury Challan'),
        ('PAID_CASH', 'Paid in Cash'),
    ]

    vat_no = models.CharField(max_length=30, unique=True, blank=True)
    txn_date = models.DateField(default=timezone.localdate)
    mushak_form = models.CharField(max_length=10, choices=MUSHAK_CHOICES, default='6.3')
    tax_category = models.CharField(max_length=20, choices=TAX_CATEGORY_CHOICES, default='LOCAL_15')
    settlement_mode = models.CharField(max_length=25, choices=SETTLEMENT_CHOICES, default='ACCRUE_PAYABLE')
    party_name = models.CharField(max_length=180)
    party_bin = models.CharField(max_length=50, blank=True)
    ref_no = models.CharField(max_length=60, blank=True)
    base_amount = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('15.00'))
    vat_amount = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    vds_amount = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    tds_amount = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    total_amount = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    remarks = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-txn_date', '-created_at']

    def save(self, *args, **kwargs):
        if not self.vat_no:
            self.vat_no = _generate_acc_code(VATRecord, 'vat_no', 'VAT')
        if self.tax_category == 'EXPORT_0':
            self.vat_rate = Decimal('0.00')
        self.vat_amount = (Decimal(self.base_amount) * Decimal(self.vat_rate) / Decimal('100.00')).quantize(Decimal('0.01'))
        self.total_amount = (Decimal(self.base_amount) + self.vat_amount).quantize(Decimal('0.01'))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.vat_no} | Mushak {self.mushak_form}"


# =========================================================
# 5. DEFAULT CHART OF ACCOUNTS SEEDER & ERP AUTO-SYNC
# =========================================================

DEFAULT_COA = [
    ('1010', 'Cash in Hand (Main Cash)', 'ASSET', 'CASH_BANK', True),
    ('1020', 'Bank Account (City / Brac / DBBL)', 'ASSET', 'CASH_BANK', True),
    ('1030', 'Mobile Wallet (bKash / Nagad)', 'ASSET', 'CASH_BANK', True),
    ('1040', 'Factory Inventory Stock (RM / WIP / FG)', 'ASSET', 'INVENTORY', True),
    ('1050', 'Accounts Receivable (Buyer Due)', 'ASSET', 'RECEIVABLE', True),
    ('1060', 'Fixed Assets (Machinery, Racks & Vehicles)', 'ASSET', 'FIXED_ASSET', True),
    ('2010', 'Accounts Payable (Supplier / Vendor Due)', 'LIABILITY', 'PAYABLE', True),
    ('2020', 'Buyer Advance & Master LC Deposits', 'LIABILITY', 'CUSTOMER_ADVANCE', True),
    ('2030', 'Accrued Expenses & Payable Bills', 'LIABILITY', 'OTHER', True),
    ('2040', 'VAT Payable (Bangladesh NBR / Mushak)', 'LIABILITY', 'TAX', True),
    ('2050', 'VDS, TDS & AIT Payable (NBR)', 'LIABILITY', 'TAX', True),
    ('2200', 'Salary & Payroll Payable', 'LIABILITY', 'OTHER', True),
    ('3010', 'Owner Capital Investment', 'EQUITY', 'CAPITAL', True),
    ('3020', 'Owner Drawings / Withdrawals', 'EQUITY', 'CAPITAL', True),
    ('3030', 'Retained Earnings', 'EQUITY', 'OTHER', True),
    ('4010', 'Export Sales Revenue (0% VAT)', 'INCOME', 'SALES', True),
    ('4020', 'Local Sales Revenue (15% VAT)', 'INCOME', 'SALES', True),
    ('4030', 'Other Miscellaneous Income', 'INCOME', 'OTHER', True),
    ('5010', 'Cost of Goods Sold (Raw Material & Landed Cost)', 'EXPENSE', 'COGS', True),
    ('5020', 'Factory & Warehouse Rent / Overhead', 'EXPENSE', 'OPERATING_EXPENSE', True),
    ('5030', 'Staff Salaries & Factory Wages', 'EXPENSE', 'OPERATING_EXPENSE', True),
    ('5040', 'Freight, Transport & Export Logistics', 'EXPENSE', 'OPERATING_EXPENSE', True),
    ('5050', 'Electricity, Internet & Utility Bills', 'EXPENSE', 'OPERATING_EXPENSE', True),
    ('5060', 'Packaging, Cartons & Poly Supplies', 'EXPENSE', 'OPERATING_EXPENSE', True),
    ('5070', 'Marketing, Samples & Merchandising Expense', 'EXPENSE', 'OPERATING_EXPENSE', True),
    ('5080', 'Damaged & Spoiled Inventory Loss', 'EXPENSE', 'OPERATING_EXPENSE', True),
    ('5095', 'Bangladesh VAT & Income Tax Expense (NBR)', 'EXPENSE', 'TAX', True),
]


def ensure_default_chart_of_accounts():
    """Ensure all standard BSK Bangladesh ERP Chart of Accounts exist."""
    code_map = {}
    for code, name, acc_type, sub_type, is_sys in DEFAULT_COA:
        obj, created = Account.objects.get_or_create(
            code=code,
            defaults={
                'name': name,
                'account_type': acc_type,
                'sub_type': sub_type,
                'is_system': is_sys,
                'is_active': True,
            },
        )
        if not created and obj.sub_type == 'OTHER' and sub_type != 'OTHER':
            obj.sub_type = sub_type
            obj.is_system = is_sys
            obj.save(update_fields=['sub_type', 'is_system'])
        code_map[code] = obj
    return code_map


def sync_erp_transactions_to_accounting():
    """
    Auto-syncs confirmed Sales Orders, Export Shipments & Purchase Orders into Double-Entry Journal
    safely without breaking if field names differ across ERP apps.
    """
    ensure_default_chart_of_accounts()

    acc_bank = Account.objects.filter(code='1020').first()
    acc_ar = Account.objects.filter(code='1050').first()
    acc_inv = Account.objects.filter(code='1040').first()
    acc_ap = Account.objects.filter(code='2010').first()
    acc_sales = Account.objects.filter(code='4010').first()

    if not all([acc_bank, acc_ar, acc_inv, acc_ap, acc_sales]):
        return

    # 1. Sync Sales Orders (SalesOrder)
    SalesOrder = safe_get_model('sales', ['SalesOrder'])
    if SalesOrder:
        synced_so_ids = set(
            JournalEntry.objects.filter(source_model='SalesOrder').values_list('source_id', flat=True)
        )
        for so in SalesOrder.objects.exclude(status__in=('CANCELLED', 'DRAFT')).all():
            if so.pk in synced_so_ids:
                continue
            amt = to_dec(
                getattr(so, 'total_amount', None)
                or getattr(so, 'total_value', None)
                or getattr(so, 'grand_total', None)
                or Decimal('0.00')
            )
            if amt <= Decimal('0.00'):
                continue
            ref = getattr(so, 'reference_id', None) or getattr(so, 'order_no', f'SO-{so.pk}')
            buyer_obj = getattr(so, 'customer', None) or getattr(so, 'buyer', None)
            buyer_name = getattr(buyer_obj, 'name', '') if buyer_obj else ''
            buyer_pk = getattr(buyer_obj, 'pk', None) if buyer_obj else None
            dt = getattr(so, 'order_date', None) or getattr(so, 'created_at', timezone.now()).date()

            with transaction.atomic():
                je = JournalEntry.objects.create(
                    entry_date=dt,
                    entry_type='SALES',
                    item_name=f"Sales Order {ref}",
                    party_type='BUYER' if buyer_pk else '',
                    party_id=buyer_pk,
                    party_name=buyer_name,
                    source_model='SalesOrder',
                    source_id=so.pk,
                    reference_no=ref,
                    narration=f"Sales Order {ref}" + (f" ({buyer_name})" if buyer_name else ""),
                    is_posted=True,
                    is_auto_synced=True,
                    is_archived=False,
                )
                JournalLine.objects.create(journal=je, account=acc_ar, debit=amt, credit=Decimal('0.00'), line_note=f'Receivable ({ref})')
                JournalLine.objects.create(journal=je, account=acc_sales, debit=Decimal('0.00'), credit=amt, line_note=f'Sales Revenue ({ref})')
                je.recalculate_totals()

    # 2. Sync Purchase Orders (PurchaseOrder)
    PurchaseOrder = safe_get_model('procurement', ['PurchaseOrder'])
    if PurchaseOrder:
        synced_po_ids = set(
            JournalEntry.objects.filter(source_model='PurchaseOrder').values_list('source_id', flat=True)
        )
        for po in PurchaseOrder.objects.exclude(status__in=('CANCELLED', 'DRAFT')).all():
            if po.pk in synced_po_ids:
                continue
            tot_cost = to_dec(
                getattr(po, 'total_amount', None)
                or getattr(po, 'grand_total', None)
                or Decimal('0.00')
            )
            if tot_cost <= Decimal('0.00'):
                continue
            po_ref = getattr(po, 'reference_id', None) or getattr(po, 'po_no', f'PO-{po.pk}')
            sup_obj = getattr(po, 'vendor', None) or getattr(po, 'supplier', None)
            sup_name = getattr(sup_obj, 'name', '') if sup_obj else ''
            sup_pk = getattr(sup_obj, 'pk', None) if sup_obj else None
            po_dt = getattr(po, 'order_date', None) or getattr(po, 'po_date', None) or timezone.localdate()

            with transaction.atomic():
                je = JournalEntry.objects.create(
                    entry_date=po_dt,
                    entry_type='PURCHASE',
                    item_name=f"PO {po_ref}" + (f" ({sup_name})" if sup_name else ""),
                    party_type='SUPPLIER' if sup_pk else '',
                    party_id=sup_pk,
                    party_name=sup_name,
                    source_model='PurchaseOrder',
                    source_id=po.pk,
                    reference_no=po_ref,
                    narration=f"Purchase Order {po_ref}" + (f" from {sup_name}" if sup_name else ""),
                    is_posted=True,
                    is_auto_synced=True,
                    is_archived=False,
                )
                JournalLine.objects.create(journal=je, account=acc_inv, debit=tot_cost, credit=Decimal('0.00'), line_note=f'Inventory Purchase ({po_ref})')
                JournalLine.objects.create(journal=je, account=acc_ap, debit=Decimal('0.00'), credit=tot_cost, line_note=f'Supplier Payable ({sup_name or po_ref})')
                je.recalculate_totals()