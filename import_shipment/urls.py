from django.urls import path
from . import views

app_name = 'import_shipment'

urlpatterns = [
    path('', views.dashboard_view, name='dashboard'),
    path('invoices-packing/', views.invoices_packing_view, name='invoices_packing'),
    path('invoice-print/<int:inv_id>/', views.invoice_print_view, name='invoice_print'),
    path('shipments-dispatch/', views.shipments_dispatch_view, name='shipments_dispatch'),
]