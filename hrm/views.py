"""
Complete, Production-Ready Views for BSK Bangladesh ERP - HRM & Payroll App:
- Uses core.permissions.erp_access_required, core.services.log_audit, and core.excel_utils.export_queryset_to_excel_csv
- Native ERP Modal support (no HTMX dependency) with full cascading Dept -> Designation -> Grade -> Auto Salary Structure
"""

import json
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time
from django.views.decorators.http import require_POST

from core.permissions import erp_access_required
from core.services import log_audit
from core.excel_utils import export_queryset_to_excel_csv

from .models import (
    AttendanceRecord,
    Department,
    Designation,
    Employee,
    EmployeeGrade,
    EmployeeHistory,
    HRConfiguration,
    HREvent,
    HRNotification,
    IncentiveRecord,
    KPIConfig,
    KPIEvaluation,
    LeaveApplication,
    LeaveBalance,
    LeaveType,
    LoanAdvance,
    OTRateConfig,
    OvertimeRecord,
    PayrollItem,
    PayrollRun,
    ProfileChangeRequest,
    PublicHoliday,
    SalaryHead,
    SalaryStructure,
    Shift,
)
from .services import (
    can_evaluate_kpi,
    check_monthly_incentive_eligibility,
    confirm_and_lock_payroll,
    generate_monthly_payroll,
    get_accessible_employees_qs,
    get_user_employee,
    import_hr_module_from_excel,
    is_hr_admin,
    is_hr_staff,
    recalculate_unlocked_payroll_for_employee,
    send_hr_notification,
    sync_overtime_from_attendance,
)


def _ensure_hr_defaults():
    Department.ensure_defaults()
    Designation.ensure_defaults()
    EmployeeGrade.ensure_defaults()
    Shift.ensure_defaults()
    LeaveType.ensure_defaults()
    SalaryHead.ensure_defaults()
    HRConfiguration.get_solo()


def _to_dec(val, default='0.00'):
    try:
        return Decimal(str(val).strip() or default)
    except (InvalidOperation, ValueError):
        return Decimal(default)


def _find_matching_structure(dept_obj, desig_obj, grade_obj):
    qs = SalaryStructure.objects.filter(is_active=True)
    if dept_obj and desig_obj and grade_obj:
        found = qs.filter(department=dept_obj, designation=desig_obj, grade=grade_obj).first()
        if found:
            return found
    if dept_obj and grade_obj:
        found = qs.filter(department=dept_obj, grade=grade_obj).first()
        if found:
            return found
    if desig_obj and grade_obj:
        found = qs.filter(designation=desig_obj, grade=grade_obj).first()
        if found:
            return found
    if grade_obj:
        found = qs.filter(grade=grade_obj).first()
        if found:
            return found
    if dept_obj and desig_obj:
        found = qs.filter(department=dept_obj, designation=desig_obj).first()
        if found:
            return found
    if dept_obj:
        return qs.filter(department=dept_obj).first()
    return None


# =====================================================================
# 1. HR DASHBOARD (FILTERS + CHARTS)
# =====================================================================

@erp_access_required()
def hr_dashboard_view(request):
    _ensure_hr_defaults()
    today = timezone.localdate()
    selected_date = parse_date(request.GET.get('date', '').strip()) or today
    selected_month = request.GET.get('month', '').strip() or today.strftime('%Y-%m')
    selected_dept = request.GET.get('dept', '').strip()

    accessible_emps = get_accessible_employees_qs(request.user, include_archived=True)
    if selected_dept:
        accessible_emps = accessible_emps.filter(department_id=selected_dept)

    active_emps = accessible_emps.filter(is_archived=False)
    archived_emps = accessible_emps.filter(is_archived=True)
    emp_ids = list(active_emps.values_list('id', flat=True))

    today_att = AttendanceRecord.objects.filter(employee_id__in=emp_ids, date=selected_date)
    present_today = today_att.filter(status__in=('PRESENT', 'HALF_DAY')).count()
    absent_today = today_att.filter(status='ABSENT').count()
    on_leave_today = today_att.filter(status='LEAVE').count()
    late_today = today_att.filter(is_late=True).count()

    dept_summary = list(
        active_emps.values('department__name')
        .annotate(emp_count=Count('id'), total_basic=Sum('basic_salary'))
        .order_by('-emp_count')
    )

    dept_labels = [d['department__name'] or 'Unassigned' for d in dept_summary]
    dept_counts = [d['emp_count'] for d in dept_summary]
    dept_salaries = [float(d['total_basic'] or 0) for d in dept_summary]

    return render(request, 'hrm/dashboard.html', {
        'active_app': 'hrm',
        'active_tab': 'dashboard',
        'today': today,
        'selected_date': selected_date.isoformat(),
        'current_month': selected_month,
        'selected_dept': selected_dept,
        'departments': Department.objects.filter(is_active=True),
        'total_employees': accessible_emps.count(),
        'active_employees': active_emps.count(),
        'archived_employees': archived_emps.count(),
        'present_today': present_today,
        'absent_today': absent_today,
        'on_leave_today': on_leave_today,
        'late_today': late_today,
        'pending_leaves': LeaveApplication.objects.filter(employee_id__in=emp_ids, status__in=('PENDING_MANAGER', 'PENDING_HR')).count(),
        'pending_kpis': KPIEvaluation.objects.filter(employee_id__in=emp_ids, status__in=('SUBMITTED', 'MANAGER_REVIEWED')).count(),
        'pending_ots': OvertimeRecord.objects.filter(employee_id__in=emp_ids, status='PENDING').count(),
        'pending_incentives': IncentiveRecord.objects.filter(employee_id__in=emp_ids, status='PENDING').count(),
        'month_payroll_total': PayrollItem.objects.filter(employee_id__in=emp_ids, payroll_month=selected_month).aggregate(s=Sum('net_salary'))['s'] or Decimal('0.00'),
        'total_basic_salary': active_emps.aggregate(s=Sum('basic_salary'))['s'] or Decimal('0.00'),
        'dept_summary': dept_summary,
        'dept_labels_json': json.dumps(dept_labels),
        'dept_counts_json': json.dumps(dept_counts),
        'dept_salaries_json': json.dumps(dept_salaries),
        'att_chart_json': json.dumps([present_today, absent_today, on_leave_today, late_today]),
        'upcoming_holidays': PublicHoliday.objects.filter(date__gte=today, is_active=True)[:5],
        'upcoming_events': HREvent.objects.filter(start_date__gte=today, is_cancelled=False)[:5],
        'recent_activities': EmployeeHistory.objects.select_related('employee', 'performed_by').filter(employee_id__in=emp_ids)[:8],
        'is_hr_staff': is_hr_staff(request.user),
    })


# =====================================================================
# 2. EMPLOYEES (NATIVE MODAL + GRADE + DYNAMIC SALARY STRUCTURE)
# =====================================================================

@erp_access_required()
def employees_view(request):
    _ensure_hr_defaults()
    q = request.GET.get('q', '').strip()
    dept_id = request.GET.get('dept', '').strip()
    desig_id = request.GET.get('desig', '').strip()
    grade_id = request.GET.get('grade', '').strip()
    show_archived = request.GET.get('archived', '') == '1'

    employees = get_accessible_employees_qs(request.user, include_archived=show_archived)
    if show_archived:
        employees = employees.filter(is_archived=True)
    if q:
        employees = employees.filter(
            Q(employee_id__icontains=q)
            | Q(full_name__icontains=q)
            | Q(phone__icontains=q)
            | Q(email__icontains=q)
            | Q(nid_number__icontains=q)
        )
    if dept_id:
        employees = employees.filter(department_id=dept_id)
    if desig_id:
        employees = employees.filter(designation_id=desig_id)
    if grade_id:
        employees = employees.filter(grade_id=grade_id)

    all_desigs = list(Designation.objects.filter(is_active=True).order_by('name'))
    all_grades = list(EmployeeGrade.objects.filter(is_active=True).order_by('code', 'name'))

    designations_payload = [
        {'id': dg.pk, 'name': dg.name, 'department_id': dg.department_id}
        for dg in all_desigs
    ]
    grades_payload = [
        {'id': g.pk, 'name': g.name, 'department_id': g.department_id, 'designation_id': g.designation_id}
        for g in all_grades
    ]
    structures_payload = [
        {
            'id': s.pk,
            'name': s.name,
            'department_id': s.department_id,
            'designation_id': s.designation_id,
            'grade_id': s.grade_id,
            'basic_salary': float(s.basic_salary or 0),
            'house_rent_pct': float(s.house_rent_pct or 0),
            'medical_allowance': float(s.medical_allowance or 0),
            'conveyance_allowance': float(s.conveyance_allowance or 0),
            'food_allowance': float(s.food_allowance or 0),
            'other_allowance': float(s.other_allowance or 0),
            'perfect_attendance_bonus': float(s.perfect_attendance_bonus or 0),
        }
        for s in SalaryStructure.objects.filter(is_active=True)
    ]

    return render(request, 'hrm/employees.html', {
        'active_app': 'hrm',
        'active_tab': 'employees',
        'employees': employees,
        'q': q,
        'selected_dept': dept_id,
        'selected_desig': desig_id,
        'selected_grade': grade_id,
        'show_archived': show_archived,
        'departments': Department.objects.filter(is_active=True),
        'designations': all_desigs,
        'grades': all_grades,
        'shifts': Shift.objects.filter(is_active=True).order_by('start_time', 'name'),
        'structures_json': json.dumps(structures_payload),
        'designations_json': json.dumps(designations_payload),
        'grades_json': json.dumps(grades_payload),
        'all_managers': Employee.objects.filter(is_archived=False),
        'can_manage_hr': is_hr_staff(request.user),
        'today_str': timezone.localdate().isoformat(),
    })


@erp_access_required()
@require_POST
def employee_save_view(request, pk=None):
    _ensure_hr_defaults()
    if not is_hr_staff(request.user):
        messages.warning(request, 'Only HR/Admin can create or edit employee records.')
        return redirect('hrm:employees')

    obj = get_object_or_404(Employee, pk=pk) if pk else None
    if obj and not get_accessible_employees_qs(request.user, include_archived=True).filter(pk=obj.pk).exists():
        messages.error(request, 'Unauthorized access.')
        return redirect('hrm:employees')

    full_name = request.POST.get('full_name', '').strip()
    dept_id = request.POST.get('department', '').strip()
    desig_id = request.POST.get('designation', '').strip()
    grade_id = request.POST.get('grade', '').strip()
    shift_id = request.POST.get('shift', '').strip()
    mgr_id = request.POST.get('reporting_manager', '').strip()

    dept = Department.objects.filter(pk=dept_id).first() if dept_id else None
    desig = Designation.objects.filter(pk=desig_id).first() if desig_id else None
    grade = EmployeeGrade.objects.filter(pk=grade_id).first() if grade_id else None
    shift = Shift.objects.filter(pk=shift_id).first() if shift_id else None
    mgr = Employee.objects.filter(pk=mgr_id).first() if mgr_id else None

    if not full_name or not dept or not desig:
        messages.error(request, 'Full Name, Department, and Designation are required.')
        return redirect('hrm:employees')

    ss = _find_matching_structure(dept, desig, grade)
    basic_val = _to_dec(request.POST.get('basic_salary', '0.00'), '0.00')
    if basic_val <= 0 and ss and ss.basic_salary > 0:
        basic_val = ss.basic_salary

    payload = {
        'full_name': full_name,
        'father_name': request.POST.get('father_name', '').strip(),
        'mother_name': request.POST.get('mother_name', '').strip(),
        'date_of_birth': parse_date(request.POST.get('date_of_birth', '').strip()) if request.POST.get('date_of_birth') else None,
        'gender': request.POST.get('gender', 'MALE').strip() or 'MALE',
        'phone': request.POST.get('phone', '').strip(),
        'email': request.POST.get('email', '').strip(),
        'present_address': request.POST.get('present_address', '').strip(),
        'permanent_address': request.POST.get('permanent_address', '').strip(),
        'nid_number': request.POST.get('nid_number', '').strip(),
        'emergency_contact': request.POST.get('emergency_contact', '').strip(),
        'department': dept,
        'designation': desig,
        'grade': grade,
        'shift': shift,
        'reporting_manager': mgr,
        'employment_type': request.POST.get('employment_type', 'PERMANENT').strip() or 'PERMANENT',
        'joining_date': parse_date(request.POST.get('joining_date', '').strip()) or timezone.localdate(),
        'basic_salary': basic_val,
        'salary_structure': ss,
        'bank_name': request.POST.get('bank_name', '').strip(),
        'bank_account_no': request.POST.get('bank_account_no', '').strip(),
        'payment_method': request.POST.get('payment_method', 'BANK').strip() or 'BANK',
        'notes': request.POST.get('notes', '').strip(),
    }

    photo = request.FILES.get('photo')
    if obj is None:
        emp = Employee.objects.create(**payload)
        if photo:
            emp.photo = photo
            emp.save(update_fields=['photo'])
        yr = timezone.localdate().year
        for lt in LeaveType.objects.filter(is_active=True):
            LeaveBalance.objects.get_or_create(
                employee=emp, leave_type=lt, year=yr, defaults={'allocated_days': Decimal(lt.annual_quota)}
            )
        EmployeeHistory.objects.create(employee=emp, action='CREATED', details='Employee profile created', performed_by=request.user)
        log_audit(request.user, 'CREATE', 'Employee', emp.id, f'{emp.employee_id} - {emp.full_name}')
        messages.success(request, f'Employee "{emp.employee_id} - {emp.full_name}" added successfully.')
    else:
        for k, v in payload.items():
            setattr(obj, k, v)
        if photo:
            obj.photo = photo
        obj.save()
        EmployeeHistory.objects.create(employee=obj, action='UPDATED', details='Employee profile updated', performed_by=request.user)
        log_audit(request.user, 'UPDATE', 'Employee', obj.id, f'{obj.employee_id} - {obj.full_name}')
        messages.success(request, f'Employee "{obj.full_name}" updated successfully.')

    return redirect('hrm:employees')


@erp_access_required()
@require_POST
def employee_archive_toggle_view(request, pk):
    if not is_hr_admin(request.user):
        messages.warning(request, 'Only HR Admin can archive or restore employees.')
        return redirect('hrm:employees')

    emp = get_object_or_404(Employee, pk=pk)
    if emp.is_archived:
        emp.is_archived = False
        emp.status = 'ACTIVE'
        emp.archived_at = None
        emp.archived_by = None
        emp.save()
        EmployeeHistory.objects.create(employee=emp, action='RESTORED', details='Restored to Active list', performed_by=request.user)
        log_audit(request.user, 'RESTORE', 'Employee', emp.id, str(emp))
        messages.success(request, f'Employee "{emp.full_name}" restored to Active list.')
        return redirect(f"{reverse('hrm:employees')}?archived=1")

    emp.is_archived = True
    emp.status = 'ARCHIVED'
    emp.archived_at = timezone.now()
    emp.archived_by = request.user
    emp.save()
    EmployeeHistory.objects.create(employee=emp, action='ARCHIVED', details='Archived (history preserved)', performed_by=request.user)
    log_audit(request.user, 'ARCHIVE', 'Employee', emp.id, str(emp))
    messages.warning(request, f'Employee "{emp.full_name}" archived.')
    return redirect('hrm:employees')



@erp_access_required()
def employee_id_card_view(request, pk):
    _ensure_hr_defaults()
    accessible_qs = get_accessible_employees_qs(request.user, include_archived=True).select_related(
        'department', 'designation', 'grade', 'shift', 'reporting_manager'
    )
    emp = get_object_or_404(accessible_qs, pk=pk)
    cfg = HRConfiguration.get_solo()

    company_name = cfg.company_name or 'BSK Bangladesh'
    company_address = cfg.company_address or 'Dhaka, Bangladesh'
    company_logo_url = ''
    try:
        from core.models import Company
        comp = Company.objects.first()
        if comp:
            if getattr(comp, 'name', ''):
                company_name = comp.name
            if getattr(comp, 'address', ''):
                company_address = comp.address
            if getattr(comp, 'logo', None):
                company_logo_url = comp.logo.url
    except Exception:
        pass

    return render(request, 'hrm/employee_id_card.html', {
        'employee': emp,
        'cfg': cfg,
        'company_name': company_name,
        'company_address': company_address,
        'company_logo_url': company_logo_url,
        'issued_date': timezone.localdate(),
    })


# =====================================================================
# 3. SEPARATE ATTENDANCE PAGE
# =====================================================================

@erp_access_required()
def attendance_page_view(request):
    _ensure_hr_defaults()
    today = timezone.localdate()
    selected_date = parse_date(request.GET.get('date', '')) or today
    show_archived = request.GET.get('archived', '') == '1'
    edit_id = request.GET.get('edit', '').strip()

    accessible_emps = get_accessible_employees_qs(request.user)
    emp_ids = list(accessible_emps.values_list('id', flat=True))

    qs = AttendanceRecord.objects.select_related('employee', 'employee__department', 'shift').filter(
        employee_id__in=emp_ids, date=selected_date
    )
    qs = qs.filter(remarks__icontains='[ARCHIVED]') if show_archived else qs.exclude(remarks__icontains='[ARCHIVED]')
    edit_obj = AttendanceRecord.objects.filter(pk=edit_id, employee_id__in=emp_ids).first() if edit_id else None

    return render(request, 'hrm/attendance.html', {
        'active_app': 'hrm',
        'active_tab': 'attendance',
        'selected_date': selected_date.isoformat(),
        'attendances': qs,
        'employees': accessible_emps,
        'att_statuses': AttendanceRecord.STATUS_CHOICES,
        'show_archived': show_archived,
        'edit_obj': edit_obj,
        'can_manage_hr': is_hr_staff(request.user),
    })


@erp_access_required()
@require_POST
def attendance_save_view(request, pk=None):
    emp_id = request.POST.get('employee', '').strip()
    att_date = parse_date(request.POST.get('date', '')) or timezone.localdate()
    status = request.POST.get('status', 'PRESENT').strip()
    c_in = parse_time(request.POST.get('check_in', '').strip()) if request.POST.get('check_in') else None
    c_out = parse_time(request.POST.get('check_out', '').strip()) if request.POST.get('check_out') else None
    remarks = request.POST.get('remarks', '').strip()

    emp = get_accessible_employees_qs(request.user).filter(pk=emp_id).first()
    if not emp:
        messages.error(request, 'Invalid or unauthorized employee selected.')
        return redirect('hrm:attendance')

    if pk:
        att = get_object_or_404(AttendanceRecord, pk=pk)
        att.employee = emp
        att.shift = emp.shift
        att.date = att_date
        att.status = status
        att.check_in = c_in
        att.check_out = c_out
        att.remarks = remarks
        att.save()
    else:
        att, _ = AttendanceRecord.objects.update_or_create(
            employee=emp,
            date=att_date,
            defaults={'shift': emp.shift, 'check_in': c_in, 'check_out': c_out, 'status': status, 'remarks': remarks},
        )

    sync_overtime_from_attendance(att)
    recalculate_unlocked_payroll_for_employee(emp, att_date.strftime('%Y-%m'))
    messages.success(request, f'Attendance saved for {emp.full_name} on {att_date}.')
    return redirect(f"{reverse('hrm:attendance')}?date={att_date.isoformat()}")


# =====================================================================
# 4. SEPARATE LEAVE PAGE
# =====================================================================

@erp_access_required()
def leave_page_view(request):
    _ensure_hr_defaults()
    show_archived = request.GET.get('archived', '') == '1'
    edit_id = request.GET.get('edit', '').strip()
    accessible_emps = get_accessible_employees_qs(request.user)
    emp_ids = list(accessible_emps.values_list('id', flat=True))

    qs = LeaveApplication.objects.select_related('employee', 'employee__department', 'leave_type').filter(employee_id__in=emp_ids)
    qs = qs.filter(status='CANCELLED') if show_archived else qs.exclude(status='CANCELLED')
    edit_obj = LeaveApplication.objects.filter(pk=edit_id, employee_id__in=emp_ids).first() if edit_id else None

    return render(request, 'hrm/leave.html', {
        'active_app': 'hrm',
        'active_tab': 'leave',
        'leaves': qs[:80],
        'employees': accessible_emps,
        'leave_types': LeaveType.objects.filter(is_active=True),
        'today': timezone.localdate().isoformat(),
        'show_archived': show_archived,
        'edit_obj': edit_obj,
        'can_manage_hr': is_hr_staff(request.user),
    })


@erp_access_required()
@require_POST
def leave_apply_view(request, pk=None):
    emp_id = request.POST.get('employee', '').strip()
    lt_id = request.POST.get('leave_type', '').strip()
    s_date = parse_date(request.POST.get('start_date', ''))
    e_date = parse_date(request.POST.get('end_date', ''))
    reason = request.POST.get('reason', '').strip()

    emp = get_accessible_employees_qs(request.user).filter(pk=emp_id).first() or get_user_employee(request.user)
    lt = LeaveType.objects.filter(pk=lt_id).first()

    if not emp or not lt or not s_date or not e_date or e_date < s_date:
        messages.error(request, 'Please provide valid Employee, Leave Type, and Date Range.')
        return redirect('hrm:leave')

    if pk:
        lv = get_object_or_404(LeaveApplication, pk=pk)
        lv.employee = emp
        lv.leave_type = lt
        lv.start_date = s_date
        lv.end_date = e_date
        lv.reason = reason or 'Leave application'
        lv.save()
        messages.success(request, f'Leave request #{lv.pk} updated.')
    else:
        cfg = HRConfiguration.get_solo()
        init_status = 'PENDING_MANAGER' if cfg.require_manager_leave_approval else 'PENDING_HR'
        lv = LeaveApplication.objects.create(
            employee=emp, leave_type=lt, start_date=s_date, end_date=e_date, reason=reason or 'Leave application', status=init_status
        )
        if emp.reporting_manager and emp.reporting_manager.user:
            send_hr_notification(
                emp.reporting_manager.user,
                f'New Leave Request: {emp.full_name}',
                f'{emp.full_name} applied for {lv.total_days}d {lt.name}.',
                reverse('hrm:approvals'),
            )
        messages.success(request, f'Leave application submitted for {emp.full_name}.')
    return redirect('hrm:leave')


# =====================================================================
# 5. SEPARATE KPI PAGE
# =====================================================================

@erp_access_required()
def kpi_page_view(request):
    _ensure_hr_defaults()
    show_archived = request.GET.get('archived', '') == '1'
    edit_id = request.GET.get('edit', '').strip()
    accessible_emps = get_accessible_employees_qs(request.user)
    emp_ids = list(accessible_emps.values_list('id', flat=True))

    qs = KPIEvaluation.objects.select_related('employee', 'kpi').filter(employee_id__in=emp_ids)
    qs = qs.filter(status='REJECTED') if show_archived else qs.exclude(status='REJECTED')
    edit_obj = KPIEvaluation.objects.filter(pk=edit_id, employee_id__in=emp_ids).first() if edit_id else None

    return render(request, 'hrm/kpi.html', {
        'active_app': 'hrm',
        'active_tab': 'kpi',
        'employees': accessible_emps,
        'kpi_configs': KPIConfig.objects.filter(is_active=True),
        'kpi_evaluations': qs[:80],
        'current_month': timezone.localdate().strftime('%Y-%m'),
        'show_archived': show_archived,
        'edit_obj': edit_obj,
        'can_manage_hr': is_hr_staff(request.user),
    })


@erp_access_required()
@require_POST
def kpi_evaluate_view(request, pk=None):
    emp_id = request.POST.get('employee', '').strip()
    kpi_id = request.POST.get('kpi', '').strip()
    period_label = request.POST.get('period_label', '').strip() or timezone.localdate().strftime('%Y-%m')
    actual_val = _to_dec(request.POST.get('actual_value', '0'))
    remarks = request.POST.get('remarks', '').strip()

    emp = Employee.objects.filter(pk=emp_id).first()
    kpi = KPIConfig.objects.filter(pk=kpi_id).first()
    if not emp or not kpi or not can_evaluate_kpi(request.user, emp):
        messages.error(request, 'Invalid or unauthorized KPI evaluation.')
        return redirect('hrm:kpi')

    if pk:
        obj = get_object_or_404(KPIEvaluation, pk=pk)
        obj.actual_value = actual_val
        obj.remarks = remarks
        obj.save()
        messages.success(request, f'KPI evaluation #{obj.pk} updated.')
    else:
        KPIEvaluation.objects.update_or_create(
            employee=emp, kpi=kpi, period_label=period_label,
            defaults={'target_value': kpi.target_value, 'actual_value': actual_val, 'evaluator': request.user, 'status': 'SUBMITTED', 'remarks': remarks},
        )
        messages.success(request, f'KPI "{kpi.name}" evaluated for {emp.full_name}.')
    return redirect('hrm:kpi')


# =====================================================================
# 6. SEPARATE OT RATE & INCENTIVE RULES PAGE
# =====================================================================

@erp_access_required()
def ot_rates_page_view(request):
    _ensure_hr_defaults()
    edit_id = request.GET.get('edit', '').strip()
    edit_obj = OTRateConfig.objects.filter(pk=edit_id).first() if edit_id else None
    emp_ids = list(get_accessible_employees_qs(request.user).values_list('id', flat=True))

    desigs_qs = Designation.objects.filter(is_active=True)
    grades_qs = EmployeeGrade.objects.filter(is_active=True)
    if edit_obj:
        if edit_obj.department_id:
            desigs_qs = desigs_qs.filter(department_id=edit_obj.department_id)
            grades_qs = grades_qs.filter(department_id=edit_obj.department_id)
        if edit_obj.designation_id:
            grades_qs = grades_qs.filter(designation_id=edit_obj.designation_id)

    return render(request, 'hrm/ot_rates.html', {
        'active_app': 'hrm',
        'active_tab': 'ot_rates',
        'rules': OTRateConfig.objects.select_related('department', 'designation', 'grade').all(),
        'overtime_records': OvertimeRecord.objects.select_related(
            'employee', 'employee__department', 'employee__designation', 'employee__grade'
        ).filter(employee_id__in=emp_ids)[:50],
        'departments': Department.objects.filter(is_active=True),
        'designations': desigs_qs,
        'grades': grades_qs,
        'edit_obj': edit_obj,
        'can_manage_hr': is_hr_admin(request.user),
    })


@erp_access_required()
@require_POST
def ot_rate_save_view(request):
    if not is_hr_admin(request.user):
        messages.error(request, 'Only HR Admin can manage OT & Incentive rates.')
        return redirect('hrm:ot_rates')

    dept_id = request.POST.get('department', '').strip()
    desig_id = request.POST.get('designation', '').strip()
    grade_id = request.POST.get('grade', '').strip()
    if not dept_id or not desig_id or not grade_id:
        messages.error(request, 'Department, Designation, and Grade are all required.')
        return redirect('hrm:ot_rates')

    extra_rates = {}
    for key, val in request.POST.items():
        if key.startswith('extra_hour_'):
            hr_str = key.replace('extra_hour_', '').strip()
            if hr_str.isdigit() and int(hr_str) >= 3 and str(val).strip() != '':
                extra_rates[str(int(hr_str))] = str(_to_dec(val, '0.00'))

    payload = {
        'department_id': dept_id,
        'designation_id': desig_id,
        'grade_id': grade_id,
        'rate_1_hour': _to_dec(request.POST.get('rate_1_hour', '100.00')),
        'rate_2_hour': _to_dec(request.POST.get('rate_2_hour', '200.00')),
        'extra_hour_rates': extra_rates,
        'daily_ot_limit_hours': _to_dec(request.POST.get('daily_ot_limit_hours', '2.00')),
        'excess_hourly_rate': _to_dec(request.POST.get('excess_hourly_rate', '120.00')),
        'incentive_amount': _to_dec(request.POST.get('incentive_amount', '1000.00')),
        'is_active': True,
    }

    edit_id = request.POST.get('edit_id', '').strip()
    if edit_id:
        OTRateConfig.objects.filter(pk=edit_id).update(**payload)
    else:
        OTRateConfig.objects.create(**payload)

    messages.success(request, 'Department + Designation + Grade OT Rate & Incentive Rule saved.')
    return redirect('hrm:ot_rates')


# =====================================================================
# 7. SEPARATE INCENTIVES PAGE
# =====================================================================

@erp_access_required()
def incentives_page_view(request):
    _ensure_hr_defaults()
    show_archived = request.GET.get('archived', '') == '1'
    edit_id = request.GET.get('edit', '').strip()
    accessible_emps = get_accessible_employees_qs(request.user)
    emp_ids = list(accessible_emps.values_list('id', flat=True))

    qs = IncentiveRecord.objects.select_related('employee').filter(employee_id__in=emp_ids)
    qs = qs.filter(status='REJECTED') if show_archived else qs.exclude(status='REJECTED')
    edit_obj = IncentiveRecord.objects.filter(pk=edit_id, employee_id__in=emp_ids).first() if edit_id else None

    return render(request, 'hrm/incentives.html', {
        'active_app': 'hrm',
        'active_tab': 'incentives',
        'employees': accessible_emps,
        'incentive_records': qs[:80],
        'overtime_records': OvertimeRecord.objects.select_related('employee').filter(employee_id__in=emp_ids)[:40],
        'current_month': timezone.localdate().strftime('%Y-%m'),
        'show_archived': show_archived,
        'edit_obj': edit_obj,
        'can_manage_hr': is_hr_staff(request.user),
    })


@erp_access_required()
@require_POST
def incentive_add_view(request, pk=None):
    if not is_hr_staff(request.user):
        messages.error(request, 'Only HR/Admin can manage incentive records.')
        return redirect('hrm:incentives')

    emp = Employee.objects.filter(pk=request.POST.get('employee', '').strip()).first()
    inc_type = request.POST.get('incentive_type', 'SPECIAL').strip()
    month = request.POST.get('payroll_month', '').strip() or timezone.localdate().strftime('%Y-%m')
    amount = _to_dec(request.POST.get('amount', '0'))
    remarks = request.POST.get('remarks', '').strip()

    if emp and amount > 0:
        if pk:
            obj = get_object_or_404(IncentiveRecord, pk=pk)
            obj.employee = emp
            obj.incentive_type = inc_type
            obj.payroll_month = month
            obj.amount = amount
            obj.remarks = remarks
            obj.save()
            messages.success(request, f'Incentive #{obj.pk} updated.')
        else:
            IncentiveRecord.objects.create(
                employee=emp, incentive_type=inc_type, payroll_month=month, amount=amount, status='PENDING', remarks=remarks
            )
            messages.success(request, f'Incentive (৳ {amount}) submitted for HR approval.')
    return redirect('hrm:incentives')


@erp_access_required()
@require_POST
def incentive_auto_generate_view(request):
    if not is_hr_staff(request.user):
        messages.error(request, 'Only HR/Admin can auto-generate incentives.')
        return redirect('hrm:incentives')

    month = request.POST.get('payroll_month', '').strip() or timezone.localdate().strftime('%Y-%m')
    emps = Employee.objects.filter(is_archived=False, status='ACTIVE').select_related('designation', 'grade')
    created_cnt, skipped_cnt = 0, 0

    for emp in emps:
        eligible, amt, reason = check_monthly_incentive_eligibility(emp, month)
        if eligible and amt > 0:
            _, created = IncentiveRecord.objects.get_or_create(
                employee=emp,
                incentive_type='PERFECT_ATTENDANCE',
                payroll_month=month,
                defaults={'amount': amt, 'status': 'PENDING', 'remarks': reason},
            )
            if created:
                created_cnt += 1
        else:
            skipped_cnt += 1

    messages.success(request, f'Auto-Incentive ({month}): {created_cnt} eligible added, {skipped_cnt} disqualified/skipped.')
    return redirect('hrm:incentives')


# =====================================================================
# 8. SEPARATE LOANS & ADVANCE PAGE
# =====================================================================

@erp_access_required()
def loans_page_view(request):
    _ensure_hr_defaults()
    show_archived = request.GET.get('archived', '') == '1'
    edit_id = request.GET.get('edit', '').strip()
    accessible_emps = get_accessible_employees_qs(request.user)
    emp_ids = list(accessible_emps.values_list('id', flat=True))

    qs = LoanAdvance.objects.select_related('employee').filter(employee_id__in=emp_ids)
    qs = qs.filter(status__in=('REJECTED', 'CLOSED')) if show_archived else qs.exclude(status__in=('REJECTED', 'CLOSED'))
    edit_obj = LoanAdvance.objects.filter(pk=edit_id, employee_id__in=emp_ids).first() if edit_id else None

    return render(request, 'hrm/loans.html', {
        'active_app': 'hrm',
        'active_tab': 'loans',
        'employees': accessible_emps,
        'loan_records': qs[:80],
        'show_archived': show_archived,
        'edit_obj': edit_obj,
        'can_manage_hr': is_hr_staff(request.user),
    })


@erp_access_required()
@require_POST
def loan_add_view(request, pk=None):
    emp = get_accessible_employees_qs(request.user).filter(pk=request.POST.get('employee', '').strip()).first()
    rec_type = request.POST.get('record_type', 'ADVANCE').strip()
    total_amt = _to_dec(request.POST.get('total_amount', '0'))
    installment = _to_dec(request.POST.get('monthly_installment', '0'))
    remarks = request.POST.get('remarks', '').strip()

    if emp and total_amt > 0:
        if pk:
            obj = get_object_or_404(LoanAdvance, pk=pk)
            obj.employee = emp
            obj.record_type = rec_type
            obj.total_amount = total_amt
            obj.monthly_installment = installment or total_amt
            obj.remarks = remarks
            obj.save()
            messages.success(request, f'Loan/Advance #{obj.pk} updated.')
        else:
            LoanAdvance.objects.create(
                employee=emp, record_type=rec_type, total_amount=total_amt,
                monthly_installment=installment or total_amt, remaining_balance=total_amt, status='PENDING', remarks=remarks
            )
            messages.success(request, f'{rec_type} application (৳ {total_amt}) submitted.')
    return redirect('hrm:loans')


# =====================================================================
# UNIVERSAL ARCHIVE / RESTORE FOR LISTS
# =====================================================================

@erp_access_required()
@require_POST
def record_archive_toggle_view(request, model_type, pk):
    if not is_hr_staff(request.user):
        messages.error(request, 'Only HR/Admin can archive or restore records.')
        return redirect(request.META.get('HTTP_REFERER') or 'hrm:dashboard')

    if model_type == 'attendance':
        obj = get_object_or_404(AttendanceRecord, pk=pk)
        if '[ARCHIVED]' in (obj.remarks or ''):
            obj.remarks = obj.remarks.replace('[ARCHIVED]', '').strip()
            messages.success(request, 'Attendance record restored.')
        else:
            obj.remarks = f'{obj.remarks} [ARCHIVED]'.strip()
            messages.success(request, 'Attendance record archived.')
        obj.save(update_fields=['remarks'])
        return redirect(request.META.get('HTTP_REFERER') or 'hrm:attendance')

    elif model_type == 'leave':
        obj = get_object_or_404(LeaveApplication, pk=pk)
        obj.status = 'PENDING_HR' if obj.status == 'CANCELLED' else 'CANCELLED'
        obj.save(update_fields=['status'])
        messages.success(request, 'Leave record archive status updated.')
        return redirect(request.META.get('HTTP_REFERER') or 'hrm:leave')

    elif model_type == 'kpi':
        obj = get_object_or_404(KPIEvaluation, pk=pk)
        obj.status = 'SUBMITTED' if obj.status == 'REJECTED' else 'REJECTED'
        obj.save(update_fields=['status'])
        messages.success(request, 'KPI record archive status updated.')
        return redirect(request.META.get('HTTP_REFERER') or 'hrm:kpi')

    elif model_type == 'incentive':
        obj = get_object_or_404(IncentiveRecord, pk=pk)
        obj.status = 'PENDING' if obj.status == 'REJECTED' else 'REJECTED'
        obj.save(update_fields=['status'])
        messages.success(request, 'Incentive record archive status updated.')
        return redirect(request.META.get('HTTP_REFERER') or 'hrm:incentives')

    elif model_type == 'loan':
        obj = get_object_or_404(LoanAdvance, pk=pk)
        obj.status = 'PENDING' if obj.status in ('REJECTED', 'CLOSED') else 'CLOSED'
        obj.save(update_fields=['status'])
        messages.success(request, 'Loan/Advance record archive status updated.')
        return redirect(request.META.get('HTTP_REFERER') or 'hrm:loans')

    return redirect('hrm:dashboard')


# =====================================================================
# 9. INTERACTIVE HR CALENDAR
# =====================================================================

@erp_access_required()
def hr_calendar_view(request):
    _ensure_hr_defaults()
    cfg = HRConfiguration.get_solo()
    raw_days = [d.strip() for d in (cfg.weekly_off_day or 'Friday').split(',') if d.strip()]
    short_map = {
        'sunday': 'sun', 'monday': 'mon', 'tuesday': 'tue',
        'wednesday': 'wed', 'thursday': 'thu', 'friday': 'fri', 'saturday': 'sat',
    }
    weekly_off_shorts = [short_map[d.lower()] for d in raw_days if d.lower() in short_map] or ['fri']

    return render(request, 'hrm/calendar.html', {
        'active_app': 'hrm',
        'active_tab': 'calendar',
        'employees': get_accessible_employees_qs(request.user),
        'departments': Department.objects.filter(is_active=True),
        'designations': Designation.objects.filter(is_active=True),
        'leave_types': LeaveType.objects.filter(is_active=True),
        'event_types': HREvent.EVENT_TYPE_CHOICES,
        'hr_events': HREvent.objects.select_related('department').all().order_by('-start_date')[:50],
        'weekly_off_day': ', '.join(raw_days) or 'Friday',
        'weekly_off_shorts': weekly_off_shorts,
        'can_manage_hr': is_hr_staff(request.user),
    })


@erp_access_required()
def hr_calendar_events_api(request):
    include_archived = request.GET.get('archived', '') == '1'
    emp_id = request.GET.get('employee', '').strip()
    dept_id = request.GET.get('dept', '').strip()
    leave_type_id = request.GET.get('leave_type', '').strip()
    event_filter = request.GET.get('event_type', '').strip()
    status_filter = request.GET.get('status', '').strip()

    emps = get_accessible_employees_qs(request.user, include_archived=include_archived)
    if emp_id:
        emps = emps.filter(pk=emp_id)
    if dept_id:
        emps = emps.filter(department_id=dept_id)
    emp_ids = list(emps.values_list('id', flat=True))
    events = []

    if not event_filter or event_filter == 'LEAVE':
        lv_qs = LeaveApplication.objects.select_related('employee', 'employee__department', 'leave_type').filter(
            employee_id__in=emp_ids
        ).exclude(status='CANCELLED')
        if leave_type_id:
            lv_qs = lv_qs.filter(leave_type_id=leave_type_id)
        if status_filter:
            lv_qs = lv_qs.filter(status=status_filter)
        for lv in lv_qs:
            color = '#059669' if lv.status == 'APPROVED' else ('#DC2626' if lv.status == 'REJECTED' else '#D97706')
            events.append({
                'id': f'leave-{lv.pk}',
                'title': f'[{lv.leave_type.code}] {lv.employee.full_name}',
                'start': lv.start_date.isoformat(),
                'end': (lv.end_date + timedelta(days=1)).isoformat(),
                'color': color,
                'extendedProps': {
                    'category': 'Leave',
                    'employee': lv.employee.full_name,
                    'department': lv.employee.department.name,
                    'leave_type': lv.leave_type.name,
                    'days': str(lv.total_days),
                    'status': lv.get_status_display(),
                    'details': lv.reason,
                },
            })

    if not event_filter or event_filter == 'HOLIDAY':
        for h in PublicHoliday.objects.filter(is_active=True):
            events.append({
                'id': f'hol-{h.pk}',
                'title': f'Holiday: {h.name}',
                'start': h.date.isoformat(),
                'color': '#7C3AED',
                'extendedProps': {'category': 'Public Holiday', 'details': h.description or h.name, 'status': 'Public Holiday'},
            })

    if not event_filter or event_filter in ('TRAINING', 'MEETING', 'COMPANY_EVENT', 'SHIFT_SCHEDULE', 'OTHER'):
        ev_qs = HREvent.objects.select_related('department').filter(is_cancelled=False)
        if event_filter:
            ev_qs = ev_qs.filter(event_type=event_filter)
        if dept_id:
            ev_qs = ev_qs.filter(Q(department_id=dept_id) | Q(department__isnull=True))
        for ev in ev_qs:
            events.append({
                'id': f'event-{ev.pk}',
                'title': ev.title,
                'start': ev.start_date.isoformat(),
                'end': (ev.end_date + timedelta(days=1)).isoformat(),
                'color': ev.color or '#0284C7',
                'extendedProps': {'category': ev.get_event_type_display(), 'details': ev.description or ev.title, 'status': 'Scheduled'},
            })

    if not event_filter or event_filter == 'BIRTHDAY':
        cur_year = timezone.localdate().year
        for emp in emps:
            if emp.date_of_birth:
                try:
                    events.append({
                        'id': f'bday-{emp.pk}',
                        'title': f'Birthday: {emp.full_name}',
                        'start': emp.date_of_birth.replace(year=cur_year).isoformat(),
                        'color': '#EC4899',
                        'extendedProps': {'category': 'Birthday', 'employee': emp.full_name, 'department': emp.department.name, 'status': 'Celebration'},
                    })
                except ValueError:
                    pass
    return JsonResponse(events, safe=False)


@erp_access_required()
@require_POST
def hr_event_save_view(request):
    if is_hr_staff(request.user):
        title = request.POST.get('title', '').strip()
        if title:
            s_date = parse_date(request.POST.get('start_date', '')) or timezone.localdate()
            e_date = parse_date(request.POST.get('end_date', '')) or s_date
            HREvent.objects.create(
                title=title,
                event_type=request.POST.get('event_type', 'COMPANY_EVENT'),
                start_date=s_date,
                end_date=max(s_date, e_date),
                department_id=request.POST.get('department') or None,
                description=request.POST.get('description', '').strip(),
                created_by=request.user,
            )
            messages.success(request, f'Event "{title}" added.')
    return redirect('hrm:calendar')


@erp_access_required()
@require_POST
def hr_event_cancel_view(request, pk):
    if not is_hr_staff(request.user):
        return JsonResponse({'ok': False}, status=403)
    ev = get_object_or_404(HREvent, pk=pk)
    ev.is_cancelled = True
    ev.save(update_fields=['is_cancelled'])
    return JsonResponse({'ok': True})


# =====================================================================
# 10. SALARY STRUCTURE
# =====================================================================

@erp_access_required()
def salary_structure_view(request):
    _ensure_hr_defaults()
    return render(request, 'hrm/salary_structure.html', {
        'active_app': 'hrm',
        'active_tab': 'salary_structure',
        'structures': SalaryStructure.objects.select_related('department', 'designation', 'grade').all(),
        'heads': SalaryHead.objects.all(),
        'departments': Department.objects.filter(is_active=True),
        'designations': Designation.objects.filter(is_active=True),
        'grades': EmployeeGrade.objects.filter(is_active=True),
        'can_manage_hr': is_hr_admin(request.user),
    })


@erp_access_required()
@require_POST
def salary_structure_save_view(request):
    if is_hr_admin(request.user):
        dept = Department.objects.filter(pk=request.POST.get('department')).first() if request.POST.get('department') else None
        desig = Designation.objects.filter(pk=request.POST.get('designation')).first() if request.POST.get('designation') else None
        grade = EmployeeGrade.objects.filter(pk=request.POST.get('grade')).first() if request.POST.get('grade') else None
        basic_val = _to_dec(request.POST.get('basic_salary', '0.00'))

        parts = [p for p in (
            dept.name if dept else '',
            desig.name if desig else '',
            grade.name if grade else '',
        ) if p]
        struct_name = ' - '.join(parts) if parts else f'Salary Structure (Basic {basic_val})'

        SalaryStructure.objects.update_or_create(
            name=struct_name,
            defaults={
                'department': dept,
                'designation': desig,
                'grade': grade,
                'basic_salary': basic_val,
                'house_rent_pct': _to_dec(request.POST.get('house_rent_pct', '50.00')),
                'medical_allowance': _to_dec(request.POST.get('medical_allowance', '1500.00')),
                'conveyance_allowance': _to_dec(request.POST.get('conveyance_allowance', '1000.00')),
                'food_allowance': _to_dec(request.POST.get('food_allowance', '1200.00')),
                'other_allowance': _to_dec(request.POST.get('other_allowance', '0.00')),
                'perfect_attendance_bonus': _to_dec(request.POST.get('perfect_attendance_bonus', '1000.00')),
            },
        )
        messages.success(request, f'Salary Structure "{struct_name}" saved.')
    return redirect('hrm:salary_structure')


# =====================================================================
# 11. PAYROLL, PAYSLIP, APPROVALS & SELF-SERVICE
# =====================================================================

@erp_access_required()
def payroll_view(request):
    _ensure_hr_defaults()
    if not is_hr_staff(request.user):
        return redirect('hrm:self_service')
    runs = PayrollRun.objects.select_related('department').all()[:20]
    selected_run_id = request.GET.get('run_id', '').strip()
    selected_run = PayrollRun.objects.filter(pk=selected_run_id).first() if selected_run_id else (runs[0] if runs else None)

    if selected_run and selected_run.status == 'DRAFT':
        for it in selected_run.items.select_related('employee').filter(is_locked=False):
            recalculate_unlocked_payroll_for_employee(it.employee, it.payroll_month)
        selected_run.refresh_from_db()

    return render(request, 'hrm/payroll.html', {
        'active_app': 'hrm',
        'active_tab': 'payroll',
        'runs': runs,
        'selected_run': selected_run,
        'payroll_items': selected_run.items.select_related('employee', 'employee__department').all() if selected_run else [],
        'departments': Department.objects.filter(is_active=True),
        'current_month': timezone.localdate().strftime('%Y-%m'),
        'is_hr_admin': is_hr_admin(request.user),
    })


def _enrich_payslip_item(it):
    if not it.is_locked:
        recalculate_unlocked_payroll_for_employee(it.employee, it.payroll_month)
        it.refresh_from_db()

    basic = Decimal(it.basic_salary or Decimal('0.00')).quantize(Decimal('0.01'))
    total_allow = Decimal(it.allowances or Decimal('0.00')).quantize(Decimal('0.01'))
    ss = getattr(it.employee, 'salary_structure', None)
    rows = []

    if ss:
        hr_pct = Decimal(ss.house_rent_pct or Decimal('0.00'))
        hr_pct_str = f"{hr_pct:.2f}".rstrip('0').rstrip('.')
        hr_amt = (basic * hr_pct / Decimal('100')).quantize(Decimal('0.01'))
        med_amt = Decimal(ss.medical_allowance or Decimal('0.00')).quantize(Decimal('0.01'))
        conv_amt = Decimal(ss.conveyance_allowance or Decimal('0.00')).quantize(Decimal('0.01'))
        food_amt = Decimal(ss.food_allowance or Decimal('0.00')).quantize(Decimal('0.01'))
        other_amt = Decimal(ss.other_allowance or Decimal('0.00')).quantize(Decimal('0.01'))

        rows.append({'name': f'House Rent Allowance ({hr_pct_str}%)', 'amount': hr_amt})
        rows.append({'name': 'Medical Allowance', 'amount': med_amt})
        rows.append({'name': 'Conveyance Allowance', 'amount': conv_amt})
        rows.append({'name': 'Food Allowance', 'amount': food_amt})
        if other_amt > 0:
            rows.append({'name': 'Other Allowance', 'amount': other_amt})

        calc_sum = sum(r['amount'] for r in rows)
        diff = (total_allow - calc_sum).quantize(Decimal('0.01'))
        if diff > 0:
            rows.append({'name': 'Additional Allowance', 'amount': diff})
    elif total_allow > 0:
        rows.append({'name': 'General Allowances', 'amount': total_allow})

    it.display_ot_hours = Decimal(int(Decimal(it.approved_ot_hours or 0))).quantize(Decimal('0.01'))
    it.allowance_rows = rows
    it.total_deductions_calc = (
        Decimal(it.loan_deduction or 0)
        + Decimal(it.advance_deduction or 0)
        + Decimal(it.unpaid_leave_deduction or 0)
        + Decimal(it.other_deduction or 0)
    ).quantize(Decimal('0.01'))
    return it


@erp_access_required()
@require_POST
def payroll_generate_view(request):
    if is_hr_staff(request.user):
        month = request.POST.get('payroll_month', '').strip() or timezone.localdate().strftime('%Y-%m')
        dept = Department.objects.filter(pk=request.POST.get('department')).first() if request.POST.get('department') else None
        run, count = generate_monthly_payroll(month, department=dept, generated_by=request.user)
        log_audit(request.user, 'GENERATE_PAYROLL', 'PayrollRun', run.id, f'{month} ({count} employees)')
        messages.success(request, f'Payroll generated for {month} ({count} employees).')
        return redirect(f"{reverse('hrm:payroll')}?run_id={run.pk}")
    return redirect('hrm:payroll')


@erp_access_required()
@require_POST
def payroll_confirm_view(request, pk):
    if is_hr_admin(request.user):
        run = get_object_or_404(PayrollRun, pk=pk)
        ok, msg = confirm_and_lock_payroll(run, request.user)
        if ok:
            log_audit(request.user, 'CONFIRM_PAYROLL', 'PayrollRun', run.id, str(run))
            messages.success(request, msg)
        else:
            messages.warning(request, msg)
        return redirect(f"{reverse('hrm:payroll')}?run_id={run.pk}")
    return redirect('hrm:payroll')


@erp_access_required()
def payslip_pdf_view(request, item_pk=None):
    my_emp = get_user_employee(request.user)
    if not is_hr_staff(request.user) and not my_emp:
        return HttpResponse('Unauthorized', status=403)

    base_qs = PayrollItem.objects.select_related(
        'employee', 'employee__department', 'employee__designation',
        'employee__grade', 'employee__shift', 'employee__salary_structure',
    )

    if item_pk is not None:
        item = get_object_or_404(base_qs, pk=item_pk)
        if not is_hr_staff(request.user) and item.employee_id != my_emp.pk:
            return HttpResponse('Unauthorized', status=403)
        items = [_enrich_payslip_item(item)]
    else:
        month = request.GET.get('month', '').strip() or timezone.localdate().strftime('%Y-%m')
        mode = request.GET.get('mode', 'ALL').strip().upper()
        emp_id = request.GET.get('employee', '').strip()
        dept_id = request.GET.get('department', '').strip()
        section_id = request.GET.get('section', '').strip()
        grade_id = request.GET.get('grade', '').strip()

        qs = base_qs.filter(payroll_month=month)
        if not is_hr_staff(request.user):
            qs = qs.filter(employee=my_emp)
        else:
            if mode == 'SINGLE' and emp_id:
                qs = qs.filter(employee_id=emp_id)
            elif mode == 'DEPARTMENT' and dept_id:
                qs = qs.filter(employee__department_id=dept_id)
            elif mode == 'SECTION' and section_id:
                qs = qs.filter(employee__shift_id=section_id)
            elif mode == 'GRADE' and grade_id:
                qs = qs.filter(employee__grade_id=grade_id)

        items = [_enrich_payslip_item(x) for x in qs]
        if not items and item_pk is None and not request.GET:
            latest = base_qs.order_by('-id').first()
            if latest:
                items = [_enrich_payslip_item(latest)]

    return render(request, 'hrm/payslip_pdf.html', {
        'items': items,
        'item': items[0] if items else None,
        'cfg': HRConfiguration.get_solo(),
        'employees': Employee.objects.filter(is_archived=False),
        'departments': Department.objects.filter(is_active=True),
        'sections': Shift.objects.filter(is_active=True),
        'grades': EmployeeGrade.objects.filter(is_active=True),
        'selected_month': request.GET.get('month', '').strip() or (items[0].payroll_month if items else timezone.localdate().strftime('%Y-%m')),
        'selected_mode': request.GET.get('mode', 'ALL').strip().upper(),
        'selected_employee': request.GET.get('employee', '').strip(),
        'selected_department': request.GET.get('department', '').strip(),
        'selected_section': request.GET.get('section', '').strip(),
        'selected_grade': request.GET.get('grade', '').strip(),
        'is_hr_staff': is_hr_staff(request.user),
    })


@erp_access_required()
def payslip_batch_view(request):
    return payslip_pdf_view(request, item_pk=None)


@erp_access_required()
def approval_center_view(request):
    _ensure_hr_defaults()
    emp_ids = list(get_accessible_employees_qs(request.user).values_list('id', flat=True))
    return render(request, 'hrm/approval_center.html', {
        'active_app': 'hrm',
        'active_tab': 'approvals',
        'pending_leaves': LeaveApplication.objects.select_related('employee', 'leave_type').filter(employee_id__in=emp_ids, status__in=('PENDING_MANAGER', 'PENDING_HR')),
        'pending_ots': OvertimeRecord.objects.select_related('employee').filter(employee_id__in=emp_ids, status='PENDING'),
        'pending_kpis': KPIEvaluation.objects.select_related('employee', 'kpi').filter(employee_id__in=emp_ids, status__in=('SUBMITTED', 'MANAGER_REVIEWED')),
        'pending_incentives': IncentiveRecord.objects.select_related('employee').filter(employee_id__in=emp_ids, status='PENDING'),
        'pending_loans': LoanAdvance.objects.select_related('employee').filter(employee_id__in=emp_ids, status='PENDING'),
        'pending_profile_reqs': ProfileChangeRequest.objects.select_related('employee').filter(employee_id__in=emp_ids, status='PENDING'),
        'is_hr_admin': is_hr_admin(request.user),
    })


@erp_access_required()
@require_POST
def approval_action_view(request):
    category = request.POST.get('category', '').strip().upper()
    rec_id = request.POST.get('record_id', '').strip()
    decision = request.POST.get('decision', '').strip().upper()
    remarks = request.POST.get('remarks', '').strip()
    handled = False

    if category == 'LEAVE' and is_hr_staff(request.user):
        lv = get_object_or_404(LeaveApplication, pk=rec_id)
        if decision == 'APPROVE':
            lv.status = 'APPROVED'
            lv.hr_approved_by = request.user
            bal, _ = LeaveBalance.objects.get_or_create(
                employee=lv.employee,
                leave_type=lv.leave_type,
                year=lv.start_date.year,
                defaults={'allocated_days': Decimal(lv.leave_type.annual_quota)},
            )
            bal.used_days += lv.total_days
            bal.save(update_fields=['used_days'])
        else:
            lv.status = 'REJECTED'
        lv.remarks = remarks
        lv.save()
        recalculate_unlocked_payroll_for_employee(lv.employee, lv.start_date.strftime('%Y-%m'))
        handled = True

    elif category == 'OT' and is_hr_staff(request.user):
        ot = get_object_or_404(OvertimeRecord, pk=rec_id)
        ot.status = 'APPROVED' if decision == 'APPROVE' else 'REJECTED'
        ot.approved_by = request.user
        ot.save()
        recalculate_unlocked_payroll_for_employee(ot.employee, ot.ot_date.strftime('%Y-%m'))
        handled = True

    elif category == 'KPI' and is_hr_staff(request.user):
        k = get_object_or_404(KPIEvaluation, pk=rec_id)
        k.status = 'APPROVED' if decision == 'APPROVE' else 'REJECTED'
        k.approved_by = request.user
        k.save()
        handled = True

    elif category == 'INCENTIVE' and is_hr_admin(request.user):
        inc = get_object_or_404(IncentiveRecord, pk=rec_id)
        inc.status = 'APPROVED' if decision == 'APPROVE' else 'REJECTED'
        inc.approved_by = request.user
        inc.save()
        recalculate_unlocked_payroll_for_employee(inc.employee, inc.payroll_month)
        handled = True

    elif category == 'LOAN' and is_hr_admin(request.user):
        ln = get_object_or_404(LoanAdvance, pk=rec_id)
        ln.status = 'APPROVED' if decision == 'APPROVE' else 'REJECTED'
        ln.approved_by = request.user
        ln.save()
        recalculate_unlocked_payroll_for_employee(ln.employee, timezone.localdate().strftime('%Y-%m'))
        handled = True

    elif category == 'PROFILE' and is_hr_staff(request.user):
        pr = get_object_or_404(ProfileChangeRequest, pk=rec_id)
        pr.status = 'APPROVED' if decision == 'APPROVE' else 'REJECTED'
        pr.reviewed_by = request.user
        pr.reviewed_at = timezone.now()
        pr.save()
        if decision == 'APPROVE' and hasattr(pr.employee, pr.field_name):
            setattr(pr.employee, pr.field_name, pr.new_value)
            pr.employee.save()
        handled = True

    if not handled:
        messages.error(request, 'You do not have permission to perform this approval action.')
        return redirect('hrm:approvals')

    messages.success(request, f'{category} #{rec_id} marked as {decision}.')
    return redirect('hrm:approvals')


@erp_access_required()
def self_service_view(request):
    _ensure_hr_defaults()
    emp = get_user_employee(request.user)
    ctx = {
        'active_app': 'hrm',
        'active_tab': 'self_service',
        'emp': emp,
        'notifications': HRNotification.objects.filter(recipient=request.user)[:15],
        'leave_types': LeaveType.objects.filter(is_active=True),
    }
    if emp:
        ctx.update({
            'my_balances': LeaveBalance.objects.select_related('leave_type').filter(employee=emp, year=timezone.localdate().year),
            'my_payslips': PayrollItem.objects.filter(employee=emp, is_locked=True)[:12],
        })
    return render(request, 'hrm/self_service.html', ctx)


@erp_access_required()
@require_POST
def profile_change_request_view(request):
    emp = get_user_employee(request.user)
    field_name = request.POST.get('field_name', '').strip()
    new_value = request.POST.get('new_value', '').strip()
    if emp and field_name in ('phone', 'email', 'present_address', 'emergency_contact') and new_value:
        ProfileChangeRequest.objects.create(employee=emp, field_name=field_name, old_value=str(getattr(emp, field_name, '')), new_value=new_value)
        messages.success(request, 'Profile update request submitted.')
    return redirect('hrm:self_service')


# =====================================================================
# 12. UNIVERSAL EXCEL TEMPLATE, IMPORT & EXPORT (USES core.excel_utils)
# =====================================================================

@erp_access_required()
def excel_template_view(request, module):
    templates = {
        'employees': ('BSK_Employees_Template', ['Employee ID (Optional)', 'Full Name *', 'Department *', 'Designation *', 'Phone', 'Email', 'Basic Salary'], [['', 'Rahim Uddin', 'Production', 'Sewing Operator', '01700000000', 'rahim@bsk.com', '16500']]),
        'attendance': ('BSK_Attendance_Template', ['Employee ID *', 'Date (YYYY-MM-DD) *', 'Status', 'Check-In (HH:MM)', 'Check-Out (HH:MM)', 'Remarks'], [['BSK-EMP-0001', '2026-11-30', 'PRESENT', '08:00', '18:30', 'On time']]),
        'leave': ('BSK_Leave_Template', ['Employee ID *', 'Leave Code (CL/SL/AL) *', 'Start Date (YYYY-MM-DD) *', 'End Date (YYYY-MM-DD) *', 'Reason'], [['BSK-EMP-0001', 'CL', '2026-12-01', '2026-12-02', 'Family work']]),
        'kpi': ('BSK_KPI_Template', ['Employee ID *', 'KPI Code *', 'Period (YYYY-MM) *', 'Actual Value *', 'Remarks'], [['BSK-EMP-0001', 'KPI-001', '2026-11', '95', 'Great performance']]),
        'incentives': ('BSK_Incentives_Template', ['Employee ID *', 'Type (KPI/PRODUCTION/SPECIAL) *', 'Month (YYYY-MM) *', 'Amount *', 'Remarks'], [['BSK-EMP-0001', 'PRODUCTION', '2026-11', '1500', 'Target achieved']]),
        'loans': ('BSK_Loans_Template', ['Employee ID *', 'Type (LOAN/ADVANCE) *', 'Total Amount *', 'Monthly Installment *', 'Remarks'], [['BSK-EMP-0001', 'ADVANCE', '5000', '2500', 'Emergency']]),
    }
    fname, headers, sample = templates.get(module, ('HR_Template', ['Column 1'], []))
    return export_queryset_to_excel_csv(fname, headers, sample)


@erp_access_required()
def excel_export_view(request, module):
    emps = get_accessible_employees_qs(request.user)
    emp_ids = list(emps.values_list('id', flat=True))

    if module == 'employees':
        rows = [[e.employee_id, e.full_name, e.department.name, e.designation.name, e.grade.code if e.grade else '-', e.phone, e.email, e.basic_salary, e.status] for e in emps]
        return export_queryset_to_excel_csv('BSK_Employees', ['Employee ID', 'Full Name', 'Department', 'Designation', 'Grade', 'Phone', 'Email', 'Basic Salary', 'Status'], rows)
    elif module == 'attendance':
        rows = [[a.date, a.employee.employee_id, a.employee.full_name, a.status, a.check_in, a.check_out, a.working_hours, a.actual_ot_minutes] for a in AttendanceRecord.objects.select_related('employee').filter(employee_id__in=emp_ids)[:500]]
        return export_queryset_to_excel_csv('BSK_Attendance', ['Date', 'Employee ID', 'Name', 'Status', 'Check-In', 'Check-Out', 'Hours', 'Actual OT Min'], rows)
    elif module == 'leave':
        rows = [[l.employee.employee_id, l.employee.full_name, l.leave_type.name, l.start_date, l.end_date, l.total_days, l.get_status_display()] for l in LeaveApplication.objects.select_related('employee', 'leave_type').filter(employee_id__in=emp_ids)[:500]]
        return export_queryset_to_excel_csv('BSK_Leaves', ['Employee ID', 'Name', 'Leave Type', 'Start Date', 'End Date', 'Days', 'Status'], rows)
    elif module == 'kpi':
        rows = [[k.employee.employee_id, k.employee.full_name, k.kpi.name, k.period_label, k.target_value, k.actual_value, k.weighted_score, k.performance_grade, k.get_status_display()] for k in KPIEvaluation.objects.select_related('employee', 'kpi').filter(employee_id__in=emp_ids)[:500]]
        return export_queryset_to_excel_csv('BSK_KPI', ['Employee ID', 'Name', 'KPI', 'Period', 'Target', 'Actual', 'Weighted Score', 'Grade', 'Status'], rows)
    elif module == 'incentives':
        rows = [[i.employee.employee_id, i.employee.full_name, i.get_incentive_type_display(), i.payroll_month, i.amount, i.get_status_display()] for i in IncentiveRecord.objects.select_related('employee').filter(employee_id__in=emp_ids)[:500]]
        return export_queryset_to_excel_csv('BSK_Incentives', ['Employee ID', 'Name', 'Type', 'Month', 'Amount', 'Status'], rows)
    elif module == 'loans':
        rows = [[ln.employee.employee_id, ln.employee.full_name, ln.get_record_type_display(), ln.total_amount, ln.monthly_installment, ln.remaining_balance, ln.get_status_display()] for ln in LoanAdvance.objects.select_related('employee').filter(employee_id__in=emp_ids)[:500]]
        return export_queryset_to_excel_csv('BSK_Loans', ['Employee ID', 'Name', 'Type', 'Total', 'Installment', 'Remaining', 'Status'], rows)
    elif module == 'payroll' and is_hr_staff(request.user):
        month = request.GET.get('month', timezone.localdate().strftime('%Y-%m'))
        rows = [[i.employee.employee_id, i.employee.full_name, i.employee.department.name, i.basic_salary, i.allowances, i.ot_amount, i.incentive_amount, i.gross_salary, i.net_salary] for i in PayrollItem.objects.select_related('employee', 'employee__department').filter(payroll_month=month)]
        return export_queryset_to_excel_csv(f'BSK_Payroll_{month}', ['Employee ID', 'Name', 'Department', 'Basic', 'Allowances', 'OT', 'Incentive', 'Gross', 'Net'], rows)
    elif module == 'calendar':
        rows = [['Leave', lv.employee.employee_id, lv.employee.full_name, lv.leave_type.name, lv.start_date, lv.end_date, lv.get_status_display()] for lv in LeaveApplication.objects.select_related('employee', 'leave_type').filter(employee_id__in=emp_ids)[:300]]
        for h in PublicHoliday.objects.filter(is_active=True):
            rows.append(['Public Holiday', '-', 'All Staff', h.name, h.date, h.date, 'Holiday'])
        return export_queryset_to_excel_csv('BSK_Calendar', ['Category', 'Employee ID', 'Employee', 'Title', 'Start', 'End', 'Status'], rows)
    return redirect(request.META.get('HTTP_REFERER') or 'hrm:dashboard')


@erp_access_required()
@require_POST
def excel_import_universal_view(request, module):
    if not is_hr_staff(request.user):
        messages.error(request, 'Only HR/Admin can import Excel files.')
        return redirect(request.META.get('HTTP_REFERER') or 'hrm:dashboard')
    f = request.FILES.get('excel_file')
    mode = request.POST.get('import_mode', 'NEW_ONLY').strip()
    if f:
        log = import_hr_module_from_excel(module, f, import_mode=mode, user=request.user)
        messages.success(request, f'{module.title()} Import Done: {log.success_rows} added/updated, {log.duplicate_rows} skipped, {log.failed_rows} failed.')
    return redirect(request.META.get('HTTP_REFERER') or 'hrm:dashboard')


# =====================================================================
# 13. HR CONFIGURATION
# =====================================================================

@erp_access_required()
def hr_configuration_view(request):
    _ensure_hr_defaults()
    if not is_hr_admin(request.user):
        return redirect('hrm:dashboard')
    cfg = HRConfiguration.get_solo()
    selected_off_days = [d.strip() for d in (cfg.weekly_off_day or 'Friday').split(',') if d.strip()]
    return render(request, 'hrm/configuration.html', {
        'active_app': 'hrm',
        'active_tab': 'configuration',
        'cfg': cfg,
        'all_weekdays': ['Friday', 'Saturday', 'Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday'],
        'selected_off_days': selected_off_days,
        'departments': Department.objects.all(),
        'designations': Designation.objects.select_related('department').all(),
        'grades': EmployeeGrade.objects.select_related('department', 'designation').all(),
        'shifts': Shift.objects.all(),
        'leave_types': LeaveType.objects.all(),
        'holidays': PublicHoliday.objects.all().order_by('-date'),
        'kpi_configs': KPIConfig.objects.all(),
    })


@erp_access_required()
@require_POST
def hr_configuration_save_view(request):
    if not is_hr_admin(request.user):
        return redirect('hrm:dashboard')
    action = request.POST.get('config_action', 'general').strip()
    obj_id = request.POST.get('obj_id', '').strip()

    if action == 'general':
        cfg = HRConfiguration.get_solo()
        cfg.employee_id_prefix = request.POST.get('employee_id_prefix', 'BSK-EMP').strip().upper() or 'BSK-EMP'
        selected_days = [d.strip() for d in request.POST.getlist('weekly_off_days') if d.strip()]
        cfg.weekly_off_day = ','.join(selected_days) if selected_days else 'Friday'
        cfg.late_grace_minutes = int(request.POST.get('late_grace_minutes', 15) or 15)
        cfg.company_name = request.POST.get('company_name', 'BSK Bangladesh').strip()
        cfg.save()
        messages.success(request, f'General HR Configuration saved (Weekly Off: {cfg.weekly_off_day}).')

    elif action in ('add_department', 'save_department'):
        name = request.POST.get('name', '').strip()
        if name:
            if obj_id:
                dept = get_object_or_404(Department, pk=obj_id)
                dept.name = name
                dept.save()
                messages.success(request, f'Department "{name}" updated.')
            else:
                Department.objects.get_or_create(name=name)
                messages.success(request, f'Department "{name}" added.')

    elif action in ('add_designation', 'save_designation'):
        name = request.POST.get('name', '').strip()
        dept_id = request.POST.get('department', '').strip()
        if name:
            if obj_id:
                desig = get_object_or_404(Designation, pk=obj_id)
                desig.name = name
                desig.department_id = dept_id or None
                desig.save()
                messages.success(request, f'Designation "{name}" updated.')
            else:
                Designation.objects.create(name=name, department_id=dept_id or None)
                messages.success(request, f'Designation "{name}" added.')

    elif action in ('add_grade', 'save_grade'):
        grade_label = request.POST.get('grade_label', '').strip() or request.POST.get('name', '').strip()
        dept_id = request.POST.get('department', '').strip()
        desig_id = request.POST.get('designation', '').strip()
        if grade_label:
            base_code = (request.POST.get('code') or grade_label).strip().upper().replace(' ', '-')[:15]
            if obj_id:
                g = get_object_or_404(EmployeeGrade, pk=obj_id)
                clean_code = base_code
                suffix = 2
                while EmployeeGrade.objects.filter(code=clean_code).exclude(pk=g.pk).exists():
                    clean_code = f"{base_code}-{suffix}"
                    suffix += 1
                g.code = clean_code
                g.name = grade_label
                g.department_id = dept_id or None
                g.designation_id = desig_id or None
                g.save()
                messages.success(request, f'Grade "{grade_label}" updated.')
            else:
                clean_code = base_code
                suffix = 2
                while EmployeeGrade.objects.filter(code=clean_code).exists():
                    clean_code = f"{base_code}-{suffix}"
                    suffix += 1
                EmployeeGrade.objects.create(
                    code=clean_code,
                    name=grade_label,
                    department_id=dept_id or None,
                    designation_id=desig_id or None,
                    is_active=True,
                )
                messages.success(request, f'Grade "{grade_label}" added.')

    elif action in ('add_shift', 'save_shift'):
        name = request.POST.get('name', '').strip()
        s_time = parse_time(request.POST.get('start_time', '').strip())
        e_time = parse_time(request.POST.get('end_time', '').strip())
        grace = int(request.POST.get('grace_minutes', 15) or 15)
        reg_hrs = _to_dec(request.POST.get('regular_hours', '8.00'))
        if name and s_time and e_time:
            if obj_id:
                sh = get_object_or_404(Shift, pk=obj_id)
                sh.name = name
                sh.start_time = s_time
                sh.end_time = e_time
                sh.grace_minutes = grace
                sh.regular_hours = reg_hrs
                sh.save()
                messages.success(request, f'Shift "{name}" updated.')
            else:
                Shift.objects.update_or_create(
                    name=name,
                    defaults={
                        'start_time': s_time,
                        'end_time': e_time,
                        'grace_minutes': grace,
                        'regular_hours': reg_hrs,
                        'is_active': True,
                    },
                )
                messages.success(request, f'Shift "{name}" saved.')
        else:
            messages.error(request, 'Shift Name, Start Time, and End Time are required.')

    elif action in ('add_holiday', 'save_holiday'):
        name = request.POST.get('name', '').strip()
        hdate = parse_date(request.POST.get('date', ''))
        if name and hdate:
            if obj_id:
                h = get_object_or_404(PublicHoliday, pk=obj_id)
                h.name = name
                h.date = hdate
                h.save()
                messages.success(request, f'Holiday "{name}" updated.')
            else:
                PublicHoliday.objects.get_or_create(date=hdate, defaults={'name': name})
                messages.success(request, f'Public Holiday "{name}" added.')

    elif action in ('add_kpi', 'save_kpi'):
        name = request.POST.get('name', '').strip()
        if name:
            if obj_id:
                k = get_object_or_404(KPIConfig, pk=obj_id)
                k.name = name
                k.category = request.POST.get('category', 'Operational').strip()
                k.target_value = _to_dec(request.POST.get('target_value', '100.00'))
                k.weight_pct = _to_dec(request.POST.get('weight_pct', '25.00'))
                k.save()
                messages.success(request, f'KPI "{name}" updated.')
            else:
                KPIConfig.objects.create(
                    name=name,
                    category=request.POST.get('category', 'Operational').strip(),
                    measurement_type=request.POST.get('measurement_type', 'HIGHER_BETTER').strip(),
                    target_value=_to_dec(request.POST.get('target_value', '100.00')),
                    weight_pct=_to_dec(request.POST.get('weight_pct', '25.00')),
                )
                messages.success(request, f'KPI "{name}" added.')

    return redirect('hrm:configuration')


@erp_access_required()
def designations_by_department_api(request):
    dept_id = request.GET.get('dept_id', '').strip()
    desig_id = request.GET.get('desig_id', '').strip()

    desig_qs = Designation.objects.filter(is_active=True)
    if dept_id:
        desig_qs = desig_qs.filter(department_id=dept_id)

    grade_qs = EmployeeGrade.objects.filter(is_active=True)
    if dept_id and desig_id:
        grade_qs = grade_qs.filter(department_id=dept_id, designation_id=desig_id)
    elif desig_id:
        grade_qs = grade_qs.filter(designation_id=desig_id)
    elif dept_id:
        grade_qs = grade_qs.filter(department_id=dept_id)

    return JsonResponse({
        'designations': [{'id': dg.pk, 'name': dg.name} for dg in desig_qs.order_by('name')],
        'grades': [{'id': g.pk, 'name': g.name} for g in grade_qs.order_by('code', 'name')],
    })