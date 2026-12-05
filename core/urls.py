from django.urls import path
from . import views
from . import views_user_role

app_name = 'core'

urlpatterns = [
    path('', views.dashboard_placeholder_view, name='dashboard_placeholder'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('settings/', views.settings_view, name='settings'),
    path('audit-log/', views.audit_log_view, name='audit_log'),
    path('lookup/<str:model_type>/', views.lookup_dropdown_view, name='lookup_dropdown'),

    # User & Role Management
    path('user-role/', views_user_role.user_role_management_view, name='user_role_management'),
    path('user-role/user/save/', views_user_role.user_save_view, name='save_erp_user'),
    path('user-role/user/archive/<int:pk>/', views_user_role.user_archive_toggle_view, name='archive_erp_user'),
    path('user-role/role/save/', views_user_role.role_save_view, name='save_erp_role'),
    path('user-role/role/archive/<int:pk>/', views_user_role.role_archive_toggle_view, name='archive_erp_role'),
    path('user-role/mail-settings/save/', views_user_role.super_admin_mail_settings_view, name='save_super_admin_mail_settings'),

    # Subscription & Billing
    path('subscription-billing/', views.subscription_billing_view, name='subscription_billing'),
    path('subscription-billing/config/save/', views.billing_config_save_view, name='billing_config_save'),
    path('subscription-billing/entry/add/', views.billing_add_entry_view, name='billing_add_entry'),
    path('subscription-billing/entry/<int:pk>/mark-paid/', views.billing_mark_paid_view, name='billing_mark_paid'),
    path('subscription-billing/entry/<int:pk>/edit/', views.billing_entry_edit_view, name='billing_entry_edit'),
    path('subscription-billing/entry/<int:pk>/delete/', views.billing_entry_delete_view, name='billing_entry_delete'),
    path('subscription-billing/notice/send/', views.billing_send_notice_view, name='billing_send_notice'),
    path('subscription-billing/notice/<int:pk>/ack/', views.billing_ack_notice_view, name='billing_ack_notice'),
]