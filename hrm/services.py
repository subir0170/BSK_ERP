"""
Core Business Logic, Access Helpers, Payroll Calculation & Excel Import Services for BSK Bangladesh ERP (hrm app):
- HR Access Helpers (works alongside core.permissions.erp_access_required)
- HR Notifications
- Whole-Hour (Floor) Dynamic Hour-Tier Overtime & Excess OT Calculation
- Monthly Perfect Attendance / Incentive Eligibility Check (1-Day Leave/Absent Disqualification Rule)
- Automated Monthly Payroll Generation & Live Unlocked Recalculation
- Payroll Confirmation, Locking & Loan/Advance Balance Settlement
- Universal HR Excel Import Engine (openpyxl) — Exports use core.excel_utils.export_queryset_to_excel_csv
"""

import calendar
from datetime import date
from decimal import Decimal, InvalidOperation
import openpyxl
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time

from core.permissions import (
    get_or_create_user_profile,
    get_user_allowed_apps,
    is_super_admin_user,
)

from .models import (
    AttendanceRecord,
    BonusRecord,
    Department,
    Designation,
    Employee,
    EmployeeGrade,
    HRConfiguration,
    HRExcelImportLog,
    HRNotification,
    IncentiveRecord,
    KPIConfig,
    KPIEvaluation,
    LeaveApplication,
    LeaveType,
    LoanAdvance,
    OTRateConfig,
    OvertimeRecord,
    PayrollItem,
    PayrollRun,
    PublicHoliday,
    SalaryStructure,
)

# =====================================================================
# 1. HR ROLE & DATA ACCESS HELPERS
# =====================================================================

HR_ADMIN_ROLES = ('SUPER_ADMIN', 'ADMIN', 'DIRECTOR', 'HR_ADMIN', 'HR_MANAGER', 'HR')
HR_STAFF_ROLES = ('SUPER_ADMIN', 'ADMIN', 'DIRECTOR', 'HR_ADMIN', 'HR_MANAGER', 'HR', 'HR_OFFICER', 'PAYROLL_OFFICER')


def _get_user_role_code_upper(user):
    if not user or not user.is_authenticated:
        return ''
    profile = get_or_create_user_profile(user)
    if profile and not profile.is_archived and profile.role and profile.role.is_active:
        return (profile.role.code or '').strip().upper()
    return str(getattr(user, 'role', '') or '').strip().upper()


def is_hr_admin(user):
    if not user or not user.is_authenticated:
        return False
    if is_super_admin_user(user):
        return True
    role_code = _get_user_role_code_upper(user)
    if role_code in HR_ADMIN_ROLES:
        return True
    allowed = get_user_allowed_apps(user)
    return '*' in allowed


def is_hr_staff(user):
    if not user or not user.is_authenticated:
        return False
    if is_hr_admin(user):
        return True
    role_code = _get_user_role_code_upper(user)
    if role_code in HR_STAFF_ROLES:
        return True
    allowed = get_user_allowed_apps(user)
    return 'hrm' in allowed and role_code != 'EMPLOYEE'


def get_user_employee(user):
    if not user or not user.is_authenticated:
        return None
    return getattr(user, 'hr_employee', None) or Employee.objects.filter(user=user).first()


def get_accessible_employees_qs(user, include_archived=False):
    """Return QuerySet of Employees the current user is authorized to view."""
    qs = Employee.objects.select_related('department', 'designation', 'grade', 'shift', 'reporting_manager')
    if not include_archived:
        qs = qs.filter(is_archived=False)

    if is_hr_staff(user):
        return qs

    emp = get_user_employee(user)
    if not emp:
        return qs.none()

    managed_dept_ids = list(Department.objects.filter(manager=emp).values_list('id', flat=True))
    return qs.filter(
        Q(pk=emp.pk) | Q(reporting_manager=emp) | Q(department_id__in=managed_dept_ids)
    ).distinct()


def can_evaluate_kpi(user, target_employee):
    """Allow HR Admin, Reporting Manager, or Department Manager to evaluate target employee's KPI."""
    if is_hr_admin(user):
        return True
    emp = get_user_employee(user)
    if not emp or emp.pk == target_employee.pk:
        return False
    if target_employee.reporting_manager_id == emp.pk:
        return True
    return target_employee.department.manager_id == emp.pk


# =====================================================================
# 2. INTERNAL HELPERS & NOTIFICATIONS
# =====================================================================

def _dec(val, default='0.00'):
    try:
        return Decimal(str(val or default).strip())
    except (InvalidOperation, ValueError):
        return Decimal(default)


def _parse_month_range(month_str):
    """Returns (year, month, month_start, month_end, days_in_month) safely for 'YYYY-MM'."""
    today = timezone.localdate()
    try:
        year, mon = map(int, str(month_str).strip().split('-'))
        _, days_in_month = calendar.monthrange(year, mon)
    except (ValueError, TypeError):
        year, mon = today.year, today.month
        _, days_in_month = calendar.monthrange(year, mon)
    return year, mon, date(year, mon, 1), date(year, mon, days_in_month), days_in_month


def _resolve_employee_salary_structure(emp):
    """Returns assigned SalaryStructure or best matching active structure by Dept/Desig/Grade."""
    if getattr(emp, 'salary_structure', None):
        return emp.salary_structure
    qs = SalaryStructure.objects.filter(is_active=True)
    if emp.department_id and emp.designation_id and emp.grade_id:
        hit = qs.filter(
            department_id=emp.department_id,
            designation_id=emp.designation_id,
            grade_id=emp.grade_id,
        ).first()
        if hit:
            return hit
    if emp.department_id and emp.grade_id:
        hit = qs.filter(department_id=emp.department_id, grade_id=emp.grade_id).first()
        if hit:
            return hit
    if emp.designation_id and emp.grade_id:
        hit = qs.filter(designation_id=emp.designation_id, grade_id=emp.grade_id).first()
        if hit:
            return hit
    if emp.grade_id:
        hit = qs.filter(grade_id=emp.grade_id).first()
        if hit:
            return hit
    return None


def _resolve_ot_rule(emp):
    """Finds the best matching active OTRateConfig for an employee."""
    if emp.department_id and emp.designation_id and emp.grade_id:
        rule = OTRateConfig.objects.filter(
            department_id=emp.department_id,
            designation_id=emp.designation_id,
            grade_id=emp.grade_id,
            is_active=True,
        ).first()
        if rule:
            return rule
    if emp.designation_id and emp.grade_id:
        rule = OTRateConfig.objects.filter(
            designation_id=emp.designation_id,
            grade_id=emp.grade_id,
            is_active=True,
        ).first()
        if rule:
            return rule
    if emp.grade_id:
        return OTRateConfig.objects.filter(grade_id=emp.grade_id, is_active=True).first()
    return None


def send_hr_notification(recipient, title, message, link=''):
    if not recipient:
        return None
    return HRNotification.objects.create(
        recipient=recipient,
        title=title[:160],
        message=message,
        link=link[:200],
    )


# =====================================================================
# 3. WHOLE-HOUR (FLOOR) OVERTIME & EXCESS OT CALCULATION AND SYNC
# =====================================================================

def _calculate_ot_amounts_for_minutes(emp, ot_minutes):
    completed_hours = int(ot_minutes or 0) // 60
    if completed_hours <= 0:
        return Decimal('0.00'), Decimal('0.00'), Decimal('0.00'), 0, Decimal('0.00')

    total_hours = Decimal(completed_hours)
    rule = _resolve_ot_rule(emp)

    regular_amount = Decimal('0.00')
    excess_minutes = 0
    excess_amount = Decimal('0.00')
    hourly_rate = Decimal('0.00')

    if rule:
        limit_hrs = Decimal(int(Decimal(rule.daily_ot_limit_hours or Decimal('2.00'))))
        regular_hrs = min(total_hours, limit_hrs)
        excess_hrs = max(Decimal('0.00'), total_hours - limit_hrs)

        tiers = getattr(rule, 'hour_tiers_list', None) or [
            (1, Decimal(rule.rate_1_hour or Decimal('0.00'))),
            (2, Decimal(rule.rate_2_hour or Decimal('0.00'))),
        ]
        tier_map = {int(hr): Decimal(str(amt)) for hr, amt in tiers}
        max_hr = max(tier_map.keys()) if tier_map else 1
        whole_hr = int(regular_hrs)

        if whole_hr > 0:
            if whole_hr in tier_map:
                regular_amount = tier_map[whole_hr].quantize(Decimal('0.01'))
            else:
                per_hr = tier_map[max_hr] / Decimal(max_hr)
                regular_amount = (per_hr * Decimal(whole_hr)).quantize(Decimal('0.01'))
            hourly_rate = (regular_amount / Decimal(whole_hr)).quantize(Decimal('0.01'))
        else:
            hourly_rate = Decimal(rule.excess_hourly_rate or Decimal('0.00')).quantize(Decimal('0.01'))

        if excess_hrs > 0:
            excess_minutes = int(excess_hrs) * 60
            excess_amount = (excess_hrs * Decimal(rule.excess_hourly_rate or Decimal('0.00'))).quantize(Decimal('0.01'))
    else:
        hourly_rate = (
            (Decimal(emp.basic_salary) / Decimal('208')).quantize(Decimal('0.01'))
            if emp.basic_salary
            else Decimal('0.00')
        )
        regular_amount = (hourly_rate * total_hours).quantize(Decimal('0.01'))

    total_ot_amount = (regular_amount + excess_amount).quantize(Decimal('0.01'))
    return total_hours.quantize(Decimal('0.01')), hourly_rate, total_ot_amount, excess_minutes, excess_amount


def sync_overtime_from_attendance(attendance_obj):
    if not attendance_obj:
        return None

    if attendance_obj.missing_checkout or (attendance_obj.actual_ot_minutes or 0) < 60:
        OvertimeRecord.objects.filter(
            employee=attendance_obj.employee,
            ot_date=attendance_obj.date,
            status='PENDING',
        ).delete()
        return None

    emp = attendance_obj.employee
    payable_hrs, hourly_rate, total_ot_amount, excess_minutes, excess_amount = _calculate_ot_amounts_for_minutes(
        emp, attendance_obj.actual_ot_minutes
    )

    ot_obj = OvertimeRecord.objects.filter(
        employee=emp,
        ot_date=attendance_obj.date,
    ).order_by('id').first()

    if not ot_obj:
        ot_obj = OvertimeRecord.objects.create(
            employee=emp,
            ot_date=attendance_obj.date,
            actual_ot_minutes=attendance_obj.actual_ot_minutes,
            approved_ot_minutes=attendance_obj.actual_ot_minutes,
            payable_ot_hours=payable_hrs,
            ot_rate=hourly_rate,
            ot_amount=total_ot_amount,
            excess_ot_minutes=excess_minutes,
            excess_ot_amount=excess_amount,
            status='PENDING',
        )
    elif ot_obj.status == 'PENDING':
        ot_obj.actual_ot_minutes = attendance_obj.actual_ot_minutes
        ot_obj.approved_ot_minutes = attendance_obj.actual_ot_minutes
        ot_obj.payable_ot_hours = payable_hrs
        ot_obj.ot_rate = hourly_rate
        ot_obj.ot_amount = total_ot_amount
        ot_obj.excess_ot_minutes = excess_minutes
        ot_obj.excess_ot_amount = excess_amount
        ot_obj.save()

    return ot_obj


# =====================================================================
# 4. MONTHLY INCENTIVE / PERFECT ATTENDANCE ELIGIBILITY CHECK
# =====================================================================

def check_monthly_incentive_eligibility(emp, month):
    _, _, month_start, month_end, _ = _parse_month_range(month)

    has_approved_leave = LeaveApplication.objects.filter(
        employee=emp,
        status='APPROVED',
        start_date__lte=month_end,
        end_date__gte=month_start,
    ).exists()
    if has_approved_leave:
        return False, Decimal('0.00'), 'Disqualified: Approved leave taken in this month'

    has_leave_or_absent_att = AttendanceRecord.objects.filter(
        employee=emp,
        date__range=(month_start, month_end),
        status__in=('LEAVE', 'ABSENT'),
    ).exists()
    if has_leave_or_absent_att:
        return False, Decimal('0.00'), 'Disqualified: Absent or Leave recorded in attendance'

    ss = _resolve_employee_salary_structure(emp)
    if ss and getattr(ss, 'perfect_attendance_bonus', Decimal('0.00')) > 0:
        amt = Decimal(ss.perfect_attendance_bonus).quantize(Decimal('0.01'))
        return True, amt, 'Eligible (0 Leave/Absent - Salary Structure Rule)'

    rule = _resolve_ot_rule(emp)
    if rule and Decimal(rule.incentive_amount or Decimal('0.00')) > 0:
        amt = Decimal(rule.incentive_amount).quantize(Decimal('0.01'))
        return True, amt, 'Eligible (0 Leave/Absent - OT/Incentive Rule)'

    return False, Decimal('0.00'), 'No Perfect Attendance Bonus / Incentive rule configured'


# =====================================================================
# 5. MONTHLY PAYROLL CALCULATION, GENERATION & LIVE RECALCULATION
# =====================================================================

def _compute_employee_month_payroll_values(emp, month):
    year, mon, month_start, month_end, days_in_month = _parse_month_range(month)

    cfg = HRConfiguration.get_solo()
    off_days = {d.strip().lower() for d in (cfg.weekly_off_day or 'Friday').split(',') if d.strip()}
    holidays = set(
        PublicHoliday.objects.filter(date__range=(month_start, month_end), is_active=True).values_list('date', flat=True)
    )

    working_days = 0
    for day_num in range(1, days_in_month + 1):
        d = date(year, mon, day_num)
        if d.strftime('%A').lower() not in off_days and d not in holidays:
            working_days += 1
    working_days = max(working_days, 1)

    att_qs = AttendanceRecord.objects.filter(employee=emp, date__range=(month_start, month_end))
    present_days = att_qs.filter(status__in=('PRESENT', 'HALF_DAY')).count()

    paid_leave_days = Decimal('0.0')
    unpaid_leave_days = Decimal('0.0')
    approved_leaves = LeaveApplication.objects.select_related('leave_type').filter(
        employee=emp,
        status='APPROVED',
        start_date__lte=month_end,
        end_date__gte=month_start,
    )
    for lv in approved_leaves:
        ov_start = max(lv.start_date, month_start)
        ov_end = min(lv.end_date, month_end)
        days_cnt = Decimal((ov_end - ov_start).days + 1)
        if lv.leave_type.is_paid:
            paid_leave_days += days_cnt
        else:
            unpaid_leave_days += days_cnt

    basic = Decimal(emp.basic_salary or Decimal('0.00')).quantize(Decimal('0.01'))
    ss = _resolve_employee_salary_structure(emp)
    if ss:
        hr_amt = (basic * Decimal(ss.house_rent_pct or 0) / Decimal('100')).quantize(Decimal('0.01'))
        allowances = (
            hr_amt
            + Decimal(ss.medical_allowance or 0)
            + Decimal(ss.conveyance_allowance or 0)
            + Decimal(ss.food_allowance or 0)
            + Decimal(ss.other_allowance or 0)
        ).quantize(Decimal('0.01'))
    else:
        allowances = Decimal('0.00')

    for att in att_qs.filter(actual_ot_minutes__gt=0):
        sync_overtime_from_attendance(att)

    approved_ots = list(
        OvertimeRecord.objects.filter(
            employee=emp,
            ot_date__range=(month_start, month_end),
            status='APPROVED',
        )
    )
    for ot in approved_ots:
        mins = ot.approved_ot_minutes or ot.actual_ot_minutes
        payable_hrs, hourly_rate, total_ot_amount, excess_minutes, excess_amount = _calculate_ot_amounts_for_minutes(emp, mins)
        if (
            Decimal(ot.payable_ot_hours or 0) != payable_hrs
            or Decimal(ot.ot_amount or 0) != total_ot_amount
            or ot.excess_ot_minutes != excess_minutes
        ):
            ot.approved_ot_minutes = mins
            ot.payable_ot_hours = payable_hrs
            ot.ot_rate = hourly_rate
            ot.ot_amount = total_ot_amount
            ot.excess_ot_minutes = excess_minutes
            ot.excess_ot_amount = excess_amount
            ot.save()

    approved_ot_hours = sum((Decimal(o.payable_ot_hours or 0) for o in approved_ots), Decimal('0.00')).quantize(Decimal('0.01'))
    ot_amount = sum((Decimal(o.ot_amount or 0) for o in approved_ots), Decimal('0.00')).quantize(Decimal('0.01'))

    inc_agg = IncentiveRecord.objects.filter(
        employee=emp,
        payroll_month=month,
        status='APPROVED',
    ).aggregate(amt=Sum('amount'))
    incentive_amount = Decimal(inc_agg['amt'] or Decimal('0.00')).quantize(Decimal('0.01'))

    bon_agg = BonusRecord.objects.filter(
        employee=emp,
        payroll_month=month,
        status='APPROVED',
    ).aggregate(amt=Sum('amount'))
    bonus_amount = Decimal(bon_agg['amt'] or Decimal('0.00')).quantize(Decimal('0.01'))

    loan_ded = Decimal('0.00')
    adv_ded = Decimal('0.00')
    for ln in LoanAdvance.objects.filter(employee=emp, status='APPROVED', remaining_balance__gt=0):
        inst = min(Decimal(ln.monthly_installment or 0), Decimal(ln.remaining_balance or 0))
        if ln.record_type == 'LOAN':
            loan_ded += inst
        else:
            adv_ded += inst

    unpaid_ded = (
        (basic / Decimal(working_days) * unpaid_leave_days).quantize(Decimal('0.01'))
        if unpaid_leave_days > 0
        else Decimal('0.00')
    )

    return {
        'working_days': working_days,
        'present_days': present_days,
        'paid_leave_days': paid_leave_days,
        'unpaid_leave_days': unpaid_leave_days,
        'basic_salary': basic,
        'allowances': allowances,
        'approved_ot_hours': approved_ot_hours,
        'ot_amount': ot_amount,
        'incentive_amount': incentive_amount,
        'bonus_amount': bonus_amount,
        'loan_deduction': loan_ded.quantize(Decimal('0.01')),
        'advance_deduction': adv_ded.quantize(Decimal('0.01')),
        'unpaid_leave_deduction': unpaid_ded,
        'payment_method': emp.payment_method or 'BANK',
    }


def recalculate_unlocked_payroll_for_employee(emp, month):
    item = PayrollItem.objects.filter(employee=emp, payroll_month=month, is_locked=False).first()
    if not item:
        return None
    vals = _compute_employee_month_payroll_values(emp, month)
    for k, v in vals.items():
        setattr(item, k, v)
    item.save()

    run = item.payroll_run
    totals = run.items.aggregate(g=Sum('gross_salary'), n=Sum('net_salary'))
    run.total_gross = totals['g'] or Decimal('0.00')
    run.total_net = totals['n'] or Decimal('0.00')
    run.save(update_fields=['total_gross', 'total_net'])
    return item


def generate_monthly_payroll(month, department=None, generated_by=None):
    emps = Employee.objects.filter(is_archived=False, status='ACTIVE').select_related('salary_structure')
    if department:
        emps = emps.filter(department=department)

    run = PayrollRun.objects.filter(payroll_month=month, department=department, status='DRAFT').first()
    if not run:
        run = PayrollRun.objects.create(
            payroll_month=month,
            department=department,
            status='DRAFT',
            generated_by=generated_by,
        )

    count = 0
    for emp in emps:
        existing = PayrollItem.objects.filter(employee=emp, payroll_month=month).first()
        if existing and existing.is_locked:
            continue
        vals = _compute_employee_month_payroll_values(emp, month)
        if existing:
            existing.payroll_run = run
            for k, v in vals.items():
                setattr(existing, k, v)
            existing.save()
        else:
            PayrollItem.objects.create(
                payroll_run=run,
                employee=emp,
                payroll_month=month,
                **vals,
            )
        count += 1

    totals = run.items.aggregate(g=Sum('gross_salary'), n=Sum('net_salary'))
    run.total_gross = totals['g'] or Decimal('0.00')
    run.total_net = totals['n'] or Decimal('0.00')
    run.save(update_fields=['total_gross', 'total_net'])
    return run, count


# =====================================================================
# 6. CONFIRM & LOCK PAYROLL (SETTLES LOAN / ADVANCE INSTALLMENTS)
# =====================================================================

@transaction.atomic
def confirm_and_lock_payroll(run, confirmed_by):
    if run.status in ('CONFIRMED', 'PAID'):
        return False, f'Payroll for {run.payroll_month} is already confirmed and locked.'

    items = list(run.items.select_related('employee').all())
    if not items:
        return False, 'Cannot confirm an empty payroll run.'

    for item in items:
        if item.is_locked:
            continue
        item.is_locked = True
        item.save(update_fields=['is_locked'])

        for rec_type, ded_amount in (('LOAN', item.loan_deduction), ('ADVANCE', item.advance_deduction)):
            remaining_to_apply = Decimal(ded_amount or Decimal('0.00'))
            if remaining_to_apply <= 0:
                continue
            active_records = LoanAdvance.objects.filter(
                employee=item.employee,
                record_type=rec_type,
                status='APPROVED',
                remaining_balance__gt=0,
            ).order_by('application_date', 'id')
            for ln in active_records:
                if remaining_to_apply <= 0:
                    break
                cut = min(remaining_to_apply, Decimal(ln.remaining_balance))
                ln.remaining_balance = (Decimal(ln.remaining_balance) - cut).quantize(Decimal('0.01'))
                if ln.remaining_balance <= 0:
                    ln.remaining_balance = Decimal('0.00')
                    ln.status = 'CLOSED'
                ln.save(update_fields=['remaining_balance', 'status'])
                remaining_to_apply -= cut

    totals = run.items.aggregate(g=Sum('gross_salary'), n=Sum('net_salary'))
    run.total_gross = totals['g'] or Decimal('0.00')
    run.total_net = totals['n'] or Decimal('0.00')
    run.status = 'CONFIRMED'
    run.confirmed_by = confirmed_by
    run.confirmed_at = timezone.now()
    run.save(update_fields=['total_gross', 'total_net', 'status', 'confirmed_by', 'confirmed_at'])

    return True, f'Payroll for {run.payroll_month} confirmed and locked ({len(items)} employees).'


# =====================================================================
# 7. UNIVERSAL HR EXCEL IMPORT ENGINE (OPENPYXL)
# =====================================================================

def import_hr_module_from_excel(module, uploaded_file, import_mode='NEW_ONLY', user=None):
    wb = openpyxl.load_workbook(uploaded_file, data_only=True)
    ws = wb.active
    rows = [r for r in ws.iter_rows(min_row=2, values_only=True) if r and any(r)]

    total = len(rows)
    success = 0
    failed = 0
    duplicates = 0
    errors = []

    Department.ensure_defaults()
    Designation.ensure_defaults()
    EmployeeGrade.ensure_defaults()
    LeaveType.ensure_defaults()

    for idx, row in enumerate(rows, start=2):
        try:
            if module == 'employees':
                emp_id = str(row[0] or '').strip().upper()
                full_name = str(row[1] or '').strip() if len(row) > 1 else ''
                dept_name = str(row[2] or '').strip() if len(row) > 2 else ''
                desig_name = str(row[3] or '').strip() if len(row) > 3 else ''
                phone = str(row[4] or '').strip() if len(row) > 4 else ''
                email = str(row[5] or '').strip() if len(row) > 5 else ''
                basic_val = _dec(row[6] if len(row) > 6 else 0)

                if not full_name or not dept_name or not desig_name:
                    failed += 1
                    errors.append(f'Row {idx}: Full Name, Department, and Designation are required.')
                    continue

                dept, _ = Department.objects.get_or_create(name=dept_name)
                desig, _ = Designation.objects.get_or_create(name=desig_name)
                existing = Employee.objects.filter(employee_id=emp_id).first() if emp_id else None

                if existing:
                    if import_mode in ('NEW_ONLY', 'SKIP_DUPLICATES'):
                        duplicates += 1
                        continue
                    existing.full_name = full_name
                    existing.department = dept
                    existing.designation = desig
                    existing.phone = phone
                    existing.email = email
                    existing.basic_salary = basic_val
                    existing.save()
                    success += 1
                else:
                    if import_mode == 'UPDATE_ONLY':
                        failed += 1
                        continue
                    Employee.objects.create(
                        employee_id=emp_id or '',
                        full_name=full_name,
                        department=dept,
                        designation=desig,
                        phone=phone,
                        email=email,
                        basic_salary=basic_val,
                    )
                    success += 1

            elif module == 'attendance':
                emp_id = str(row[0] or '').strip().upper()
                att_date = parse_date(str(row[1] or '').strip()[:10]) if len(row) > 1 else None
                status = str(row[2] or 'PRESENT').strip().upper() if len(row) > 2 else 'PRESENT'
                c_in = parse_time(str(row[3] or '').strip()[:8]) if len(row) > 3 and row[3] else None
                c_out = parse_time(str(row[4] or '').strip()[:8]) if len(row) > 4 and row[4] else None
                remarks = str(row[5] or '').strip() if len(row) > 5 else ''

                emp = Employee.objects.filter(employee_id=emp_id).first()
                if not emp or not att_date:
                    failed += 1
                    errors.append(f'Row {idx}: Valid Employee ID and Date required.')
                    continue

                exists = AttendanceRecord.objects.filter(employee=emp, date=att_date).exists()
                if exists and import_mode in ('NEW_ONLY', 'SKIP_DUPLICATES'):
                    duplicates += 1
                    continue
                att, _ = AttendanceRecord.objects.update_or_create(
                    employee=emp,
                    date=att_date,
                    defaults={'shift': emp.shift, 'status': status, 'check_in': c_in, 'check_out': c_out, 'remarks': remarks},
                )
                sync_overtime_from_attendance(att)
                success += 1

            elif module == 'leave':
                emp_id = str(row[0] or '').strip().upper()
                lt_code = str(row[1] or 'CL').strip().upper() if len(row) > 1 else 'CL'
                s_date = parse_date(str(row[2] or '').strip()[:10]) if len(row) > 2 else None
                e_date = parse_date(str(row[3] or '').strip()[:10]) if len(row) > 3 else s_date
                reason = str(row[4] or 'Imported Leave').strip() if len(row) > 4 else 'Imported Leave'

                emp = Employee.objects.filter(employee_id=emp_id).first()
                lt = LeaveType.objects.filter(code=lt_code).first() or LeaveType.objects.first()
                if not emp or not lt or not s_date or not e_date:
                    failed += 1
                    continue
                LeaveApplication.objects.create(
                    employee=emp, leave_type=lt, start_date=s_date, end_date=e_date, reason=reason, status='PENDING_HR'
                )
                success += 1

            elif module == 'kpi':
                emp_id = str(row[0] or '').strip().upper()
                kpi_code = str(row[1] or '').strip().upper() if len(row) > 1 else ''
                period = str(row[2] or timezone.localdate().strftime('%Y-%m')).strip() if len(row) > 2 else timezone.localdate().strftime('%Y-%m')
                actual = _dec(row[3] if len(row) > 3 else 0)
                remarks = str(row[4] or '').strip() if len(row) > 4 else ''

                emp = Employee.objects.filter(employee_id=emp_id).first()
                kpi = KPIConfig.objects.filter(code=kpi_code).first()
                if not emp or not kpi:
                    failed += 1
                    continue
                KPIEvaluation.objects.update_or_create(
                    employee=emp, kpi=kpi, period_label=period,
                    defaults={'target_value': kpi.target_value, 'actual_value': actual, 'evaluator': user, 'remarks': remarks},
                )
                success += 1

            elif module == 'incentives':
                emp_id = str(row[0] or '').strip().upper()
                inc_type = str(row[1] or 'SPECIAL').strip().upper() if len(row) > 1 else 'SPECIAL'
                month = str(row[2] or timezone.localdate().strftime('%Y-%m')).strip() if len(row) > 2 else timezone.localdate().strftime('%Y-%m')
                amt = _dec(row[3] if len(row) > 3 else 0)
                remarks = str(row[4] or '').strip() if len(row) > 4 else ''

                emp = Employee.objects.filter(employee_id=emp_id).first()
                if not emp or amt <= 0:
                    failed += 1
                    continue
                IncentiveRecord.objects.create(
                    employee=emp, incentive_type=inc_type, payroll_month=month, amount=amt, status='PENDING', remarks=remarks
                )
                success += 1

            elif module == 'loans':
                emp_id = str(row[0] or '').strip().upper()
                rec_type = str(row[1] or 'ADVANCE').strip().upper() if len(row) > 1 else 'ADVANCE'
                total_amt = _dec(row[2] if len(row) > 2 else 0)
                inst_amt = _dec(row[3] if len(row) > 3 else total_amt)
                remarks = str(row[4] or '').strip() if len(row) > 4 else ''

                emp = Employee.objects.filter(employee_id=emp_id).first()
                if not emp or total_amt <= 0:
                    failed += 1
                    continue
                LoanAdvance.objects.create(
                    employee=emp, record_type=rec_type, total_amount=total_amt,
                    monthly_installment=inst_amt or total_amt, remaining_balance=total_amt, status='PENDING', remarks=remarks
                )
                success += 1
        except Exception as exc:
            failed += 1
            errors.append(f'Row {idx}: {exc}')

    return HRExcelImportLog.objects.create(
        module_name=module.title(),
        file_name=uploaded_file.name,
        import_mode=import_mode,
        total_rows=total,
        success_rows=success,
        failed_rows=failed,
        duplicate_rows=duplicates,
        error_summary='\n'.join(errors[:50]),
        uploaded_by=user,
    )