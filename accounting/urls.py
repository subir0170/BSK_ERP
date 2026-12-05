"""
URL patterns for Accounting & Financial ERP App (Separate Pages + Edit & Archive Only).
"""

from django.urls import path
from . import views

app_name = 'accounting'

urlpatterns = [
    # Separate Module Pages
    path('', views.accounting_dashboard_view, name='dashboard'),
    path('reports/', views.accounting_dashboard_view, name='financial_reports'),
    path('income-statement/', views.income_statement_view, name='income_statement'),
    path('balance-sheet/', views.balance_sheet_view, name='balance_sheet'),
    path('expenses/', views.expenses_view, name='expenses'),
    path('general-ledger/', views.general_ledger_view, name='general_ledger'),
    path('party-ledger/', views.party_ledger_view, name='party_ledger'),
    path('chart-of-accounts/', views.chart_of_accounts_view, name='chart_of_accounts'),
    path('account-codes/', views.chart_of_accounts_view, name='account_codes'),
    path('asset-register/', views.asset_register_view, name='asset_register'),
    path('salary-report/', views.salary_report_view, name='salary_report'),

    # Quick ERP Actions, Edit & Archive/Restore (Permanent Delete Disabled)
    path('voucher/save/', views.voucher_save_view, name='create_voucher'),
    path('voucher/archive/<int:pk>/', views.voucher_archive_toggle_view, name='archive_voucher'),
    path('inventory-loss/create/', views.inventory_loss_create_view, name='create_inventory_loss'),
    path('vat-tax/create/', views.vat_tax_create_view, name='create_vat_tax'),

    # Account Codes Save & Archive/Restore
    path('account/save/', views.account_save_view, name='save_account'),
    path('account/archive/<int:pk>/', views.account_archive_toggle_view, name='archive_account'),

    # Fixed Assets Save & Archive/Restore
    path('asset/save/', views.asset_save_view, name='save_asset'),
    path('asset/archive/<int:pk>/', views.asset_archive_toggle_view, name='archive_asset'),

    # Export & Import
    path('export/', views.accounting_export_view, name='export_data'),
    path('import-accounts/', views.import_accounts_view, name='import_accounts'),
]