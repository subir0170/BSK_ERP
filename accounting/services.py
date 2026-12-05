"""
Shared Double-Entry Journal Service for BSK Bag Manufacturing ERP.
Used by HRM (Payroll), Inventory (Manual Stock Out), and Accounting modules.
"""

from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from .models import Account, JournalEntry, JournalLine, ensure_default_chart_of_accounts

# Backward-compatible code aliases from earlier ERP modules
LEGACY_CODE_MAP = {
    '1200': '1040',  # Inventory Stock Asset
    '1100': '1050',  # Accounts Receivable
    '1500': '1060',  # Fixed Assets
    '2100': '2040',  # VAT Payable
    '2110': '2050',  # VDS/TDS/AIT Payable
    '5040': '5080',  # Damaged / Manual Stock Out Loss
}


def _resolve_account(code):
    """Resolve an account by code, falling back to legacy alias if needed."""
    acc = Account.objects.filter(code=code).first()
    if acc:
        return acc
    mapped = LEGACY_CODE_MAP.get(code)
    if mapped:
        return Account.objects.filter(code=mapped).first()
    return None


@transaction.atomic
def create_double_entry_journal(
    entry_date=None,
    entry_type='GENERAL',
    debit_account_code='',
    credit_account_code='',
    amount=Decimal('0.00'),
    narration='',
    work_order=None,
    party_type='',
    party_id=None,
    party_name='',
    reference_no='',
    item_name='',
    user=None,
):
    """Create a balanced 2-line double-entry journal voucher."""
    ensure_default_chart_of_accounts()
    amt = Decimal(str(amount or '0.00')).quantize(Decimal('0.01'))
    if amt <= Decimal('0.00'):
        return None

    dr_acc = _resolve_account(debit_account_code)
    cr_acc = _resolve_account(credit_account_code)
    if not dr_acc or not cr_acc:
        return None

    je = JournalEntry.objects.create(
        entry_date=entry_date or timezone.localdate(),
        entry_type=entry_type,
        item_name=item_name or narration[:120],
        work_order=work_order,
        party_type=party_type or '',
        party_id=party_id,
        party_name=party_name or '',
        reference_no=reference_no or '',
        narration=narration or f'{dr_acc.name} to {cr_acc.name}',
        total_debit=amt,
        total_credit=amt,
        is_posted=True,
        is_archived=False,
        created_by=user,
    )
    JournalLine.objects.create(
        journal=je, account=dr_acc, debit=amt, credit=Decimal('0.00'), line_note=je.narration[:200]
    )
    JournalLine.objects.create(
        journal=je, account=cr_acc, debit=Decimal('0.00'), credit=amt, line_note=je.narration[:200]
    )
    return je