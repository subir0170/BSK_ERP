from django.urls import path
from . import views

app_name = 'hrm'

urlpatterns = [
    # 1. HR Dashboard
    path('', views.hr_dashboard_view, name='dashboard'),

    # 2. Employees (Create / Edit / Archive / Restore / ID Card)
    path('employees/', views.employees_view, name='employees'),
    path('employees/save/', views.employee_save_view, name='employee_add'),
    path('employees/<int:pk>/save/', views.employee_save_view, name='employee_edit'),
    path('employees/<int:pk>/archive/', views.employee_archive_toggle_view, name='employee_archive_toggle'),
    path('employees/<int:pk>/id-card/', views.employee_id_card_view, name='employee_id_card'),

    # 3. Attendance
    path('attendance/', views.attendance_page_view, name='attendance'),
    path('attendance/save/', views.attendance_save_view, name='attendance_save'),
    path('attendance/<int:pk>/edit/', views.attendance_save_view, name='attendance_edit'),
    path('attendance/<int:pk>/archive/', views.record_archive_toggle_view, {'model_type': 'attendance'}, name='attendance_archive'),

    # 4. Leave
    path('leave/', views.leave_page_view, name='leave'),
    path('leave/apply/', views.leave_apply_view, name='leave_apply'),
    path('leave/<int:pk>/edit/', views.leave_apply_view, name='leave_edit'),
    path('leave/<int:pk>/archive/', views.record_archive_toggle_view, {'model_type': 'leave'}, name='leave_archive'),
    path('attendance-leave/', views.attendance_page_view, name='attendance_leave'),

    # 5. HR Calendar
    path('calendar/', views.hr_calendar_view, name='calendar'),
    path('calendar/events/', views.hr_calendar_events_api, name='calendar_events_api'),
    path('calendar/event/add/', views.hr_event_save_view, name='hr_event_add'),
    path('calendar/event/<int:pk>/cancel/', views.hr_event_cancel_view, name='hr_event_cancel'),

    # 6. KPI
    path('kpi/', views.kpi_page_view, name='kpi'),
    path('kpi/evaluate/', views.kpi_evaluate_view, name='kpi_evaluate'),
    path('kpi/<int:pk>/edit/', views.kpi_evaluate_view, name='kpi_edit'),
    path('kpi/<int:pk>/archive/', views.record_archive_toggle_view, {'model_type': 'kpi'}, name='kpi_archive'),

    # 7. OT Rates & Rules
    path('ot-rates/', views.ot_rates_page_view, name='ot_rates'),
    path('ot-rates/save/', views.ot_rate_save_view, name='ot_rate_save'),

    # 8. Incentives
    path('incentives/', views.incentives_page_view, name='incentives'),
    path('incentives/add/', views.incentive_add_view, name='incentive_add'),
    path('incentives/auto-generate/', views.incentive_auto_generate_view, name='incentive_auto_generate'),
    path('incentives/<int:pk>/edit/', views.incentive_add_view, name='incentive_edit'),
    path('incentives/<int:pk>/archive/', views.record_archive_toggle_view, {'model_type': 'incentive'}, name='incentive_archive'),

    # 9. Loans & Salary Advance
    path('loans/', views.loans_page_view, name='loans'),
    path('loans/add/', views.loan_add_view, name='loan_add'),
    path('loans/<int:pk>/edit/', views.loan_add_view, name='loan_edit'),
    path('loans/<int:pk>/archive/', views.record_archive_toggle_view, {'model_type': 'loan'}, name='loan_archive'),
    path('performance-benefits/', views.kpi_page_view, name='performance_benefits'),

    # 10. Salary Structure
    path('salary-structure/', views.salary_structure_view, name='salary_structure'),
    path('salary-structure/save/', views.salary_structure_save_view, name='salary_structure_save'),

    # 11. Payroll & A4 Payslip
    path('payroll/', views.payroll_view, name='payroll'),
    path('payroll/generate/', views.payroll_generate_view, name='payroll_generate'),
    path('payroll/<int:pk>/confirm/', views.payroll_confirm_view, name='payroll_confirm'),
    path('payroll/payslip/', views.payslip_batch_view, name='payslip_batch'),
    path('payroll/payslip/<int:item_pk>/pdf/', views.payslip_pdf_view, name='payslip_pdf'),

    # 12. Approval Center & Self-Service
    path('approvals/', views.approval_center_view, name='approvals'),
    path('approvals/action/', views.approval_action_view, name='approval_action'),
    path('self-service/', views.self_service_view, name='self_service'),
    path('self-service/profile-request/', views.profile_change_request_view, name='profile_change_request'),

    # 13. Universal Excel Export, Template & Import
    path('excel/export/<str:module>/', views.excel_export_view, name='excel_export'),
    path('excel/template/<str:module>/', views.excel_template_view, name='excel_template'),
    path('excel/import/<str:module>/', views.excel_import_universal_view, name='excel_import'),
    path('excel/import/employees/', views.excel_import_universal_view, {'module': 'employees'}, name='excel_import_employees'),

    # 14. HR Configuration & Dynamic API
    path('configuration/', views.hr_configuration_view, name='configuration'),
    path('configuration/save/', views.hr_configuration_save_view, name='configuration_save'),
    path('api/designations-by-dept/', views.designations_by_department_api, name='designations_by_dept'),
]