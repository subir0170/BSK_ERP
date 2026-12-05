from django.urls import path
from . import views

app_name = 'manufacturing'

urlpatterns = [
    path('', views.dashboard_view, name='dashboard'),
    path('bom-recipes/', views.bom_recipes_view, name='bom_recipes'),
    path('work-orders/', views.work_orders_production_view, name='work_orders_production'),
]