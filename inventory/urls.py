from django.urls import path
from . import views

app_name = 'inventory'

urlpatterns = [
    path('', views.dashboard_view, name='dashboard'),
    path('products-materials/', views.products_materials_view, name='products_materials'),
    path('categories-units/', views.categories_units_view, name='categories_units'),
    path('warehouses-stock/', views.warehouses_stock_view, name='warehouses_stock'),
    path('stock-movements/', views.stock_movements_transfers_view, name='stock_movements_transfers'),
]