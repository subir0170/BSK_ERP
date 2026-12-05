from django.urls import path
from . import views

app_name = 'procurement'

urlpatterns = [
    path('', views.dashboard_view, name='dashboard'),
    path('suppliers-requisitions/', views.suppliers_requisitions_view, name='suppliers_requisitions'),
    path('rfq-tenders/', views.rfq_tenders_view, name='rfq_tenders'),
    path('purchase-orders-grn/', views.purchase_orders_grn_view, name='purchase_orders_grn'),
]