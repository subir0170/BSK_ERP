from django.urls import path
from . import views

app_name = 'sales'

urlpatterns = [
    path('', views.dashboard_view, name='dashboard'),
    path('customers-leads/', views.customers_leads_view, name='customers_leads'),
    path('designs-samples/', views.designs_samples_view, name='designs_samples'),
    path('quotations/', views.quotations_view, name='quotations'),
    path('sales-orders/', views.sales_orders_delivery_view, name='sales_orders_delivery'),
]