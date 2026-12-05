"""
Advanced HR & Payroll Models for BSK Bangladesh ERP (hrm app):
- Master & Config: Department, Designation, EmployeeGrade, Shift, PublicHoliday, HRConfiguration
- Employee Core: Employee (Auto BSK-EMP-0001, Archive/Restore), EmployeeDocument, EmployeeHistory, ProfileChangeRequest
- Attendance & Leave: AttendanceRecord, AttendanceCorrection, LeaveType, LeaveBalance, LeaveApplication
- Calendar & Notifications: HREvent, HRNotification
- Performance, OT & Benefits: KPIConfig, KPIEvaluation, OTRateConfig, OvertimeRecord, IncentiveRule, IncentiveRecord, BonusRecord
- Salary, Loan & Payroll: SalaryHead, SalaryStructure, EmployeeSalaryRevision, LoanAdvance, PayrollRun, PayrollItem, PayrollAdjustment
- Excel Import History: HRExcelImportLog
- Backward-compatibility aliases: SalaryGrade, Payslip
"""

from decimal import Decimal
from django.conf import settings
from django.db import models
from django.utils import timezone
from core.image_utils import convert_image_to_webp


def _generate_hr_code(model_cls, field_name, prefix, pad=4, yearly=False):
    full_prefix = f"{prefix}-{timezone.localdate().year}-" if yearly else f"{prefix}-"
    last_obj = (
        model_cls.objects.filter(**{f"{field_name}__startswith": full_prefix})
        .order_by(f"-{field_name}")
        .first()
    )
    next_num = 1
    if last_obj:
        last_val = getattr(last_obj, field_name) or ''
        try:
            next_num = int(last_val.split('-')[-1]) + 1
        except (ValueError, IndexError):
            next_num = 1

    code = f"{full_prefix}{next_num:0{pad}d}"
    while model_cls.objects.filter(**{field_name: code}).exists():
        next_num += 1
        code = f"{full_prefix}{next_num:0{pad}d}"
    return code


# =====================================================================
# 1. MASTER & CONFIGURATION MODELS
# =====================================================================

class Department(models.Model):
    code = models.CharField(max_length=25, unique=True, blank=True)
    name = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    manager = models.ForeignKey(
        'Employee', on_delete=models.SET_NULL, null=True, blank=True, related_name='managed_departments'
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def save(self, *args, **kwargs):
        if not self.code:
            self.code = _generate_hr_code(Department, 'code', 'DEPT', pad=3)
        super().save(*args, **kwargs)

    @classmethod
    def ensure_defaults(cls):
        for name in (
            'HR & Admin',
            'Sales & Merchandising',
            'Production',
            'Quality Control (QC)',
            'Inventory & Store',
            'Accounts & Finance',
        ):
            cls.objects.get_or_create(name=name)

    def __str__(self):
        return f"{self.code} - {self.name}"


class Designation(models.Model):
    name = models.CharField(max_length=120, unique=True)
    department = models.ForeignKey(
        Department, on_delete=models.SET_NULL, null=True, blank=True, related_name='designations'
    )
    level = models.PositiveIntegerField(default=1)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['level', 'name']

    @classmethod
    def ensure_defaults(cls):
        for idx, name in enumerate(
            (
                'Director',
                'HR Manager',
                'Department Manager',
                'Merchandiser',
                'Production Supervisor',
                'Sewing Operator',
                'QC Inspector',
                'Store Keeper',
            ),
            start=1,
        ):
            cls.objects.get_or_create(name=name, defaults={'level': idx})

    def __str__(self):
        return self.name


class EmployeeGrade(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    department = models.ForeignKey(
        Department, on_delete=models.SET_NULL, null=True, blank=True, related_name='grades'
    )
    designation = models.ForeignKey(
        Designation, on_delete=models.SET_NULL, null=True, blank=True, related_name='grades'
    )
    min_basic = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    max_basic = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    default_ot_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    @classmethod
    def ensure_defaults(cls):
        defaults = [
            ('G1', 'Grade 1 - Executive / Management', Decimal('45000.00'), Decimal('150000.00'), Decimal('0.00')),
            ('G2', 'Grade 2 - Officer / Supervisor', Decimal('22000.00'), Decimal('45000.00'), Decimal('150.00')),
            ('G3', 'Grade 3 - Skilled Operator', Decimal('14000.00'), Decimal('22000.00'), Decimal('110.00')),
            ('G4', 'Grade 4 - Helper / General Staff', Decimal('12500.00'), Decimal('14500.00'), Decimal('85.00')),
        ]
        for code, name, mn, mx, ot in defaults:
            cls.objects.get_or_create(
                code=code, defaults={'name': name, 'min_basic': mn, 'max_basic': mx, 'default_ot_rate': ot}
            )

    def __str__(self):
        return f"{self.code} - {self.name}"


class Shift(models.Model):
    name = models.CharField(max_length=80, unique=True)
    start_time = models.TimeField()
    end_time = models.TimeField()
    grace_minutes = models.PositiveIntegerField(default=15)
    regular_hours = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('8.00'))
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['start_time']

    @classmethod
    def ensure_defaults(cls):
        from datetime import time

        cls.objects.get_or_create(
            name='Day Shift (08:00 - 17:00)',
            defaults={
                'start_time': time(8, 0),
                'end_time': time(17, 0),
                'grace_minutes': 15,
                'regular_hours': Decimal('8.00'),
            },
        )
        cls.objects.get_or_create(
            name='Office Shift (09:00 - 18:00)',
            defaults={
                'start_time': time(9, 0),
                'end_time': time(18, 0),
                'grace_minutes': 15,
                'regular_hours': Decimal('8.00'),
            },
        )

    def __str__(self):
        return self.name


class PublicHoliday(models.Model):
    name = models.CharField(max_length=150)
    date = models.DateField(unique=True)
    description = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['date']

    def __str__(self):
        return f"{self.date} - {self.name}"


class HRConfiguration(models.Model):
    """Central Admin-manageable HR & Payroll settings (Singleton)."""

    employee_id_prefix = models.CharField(max_length=20, default='BSK-EMP')
    weekly_off_day = models.CharField(max_length=20, default='Friday')
    late_grace_minutes = models.PositiveIntegerField(default=15)
    require_manager_leave_approval = models.BooleanField(default=True)
    require_hr_leave_approval = models.BooleanField(default=True)
    require_hr_ot_approval = models.BooleanField(default=True)
    require_hr_kpi_approval = models.BooleanField(default=True)
    require_hr_incentive_approval = models.BooleanField(default=True)
    perfect_attendance_bonus = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('1000.00'))
    company_name = models.CharField(max_length=200, default='BSK Bangladesh')
    company_address = models.CharField(max_length=255, default='Dhaka, Bangladesh')
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get_solo(cls):
        obj = cls.objects.first()
        if not obj:
            obj = cls.objects.create()
        return obj

    def __str__(self):
        return f"HR Config ({self.company_name})"


# =====================================================================
# 2. EMPLOYEE MANAGEMENT (ARCHIVE / RESTORE — NO PERMANENT DELETE)
# =====================================================================

class Employee(models.Model):
    GENDER_CHOICES = [('MALE', 'Male'), ('FEMALE', 'Female'), ('OTHER', 'Other')]
    EMPLOYMENT_TYPE_CHOICES = [
        ('PERMANENT', 'Permanent'),
        ('PROBATION', 'Probation'),
        ('CONTRACT', 'Contractual'),
        ('DAILY', 'Daily Basis'),
    ]
    PAYMENT_METHOD_CHOICES = [
        ('BANK', 'Bank Transfer'),
        ('CASH', 'Cash'),
        ('MOBILE_BANKING', 'bKash / Nagad / Rocket'),
    ]
    STATUS_CHOICES = [
        ('ACTIVE', 'Active'),
        ('ON_LEAVE', 'On Leave'),
        ('SUSPENDED', 'Suspended'),
        ('ARCHIVED', 'Archived'),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='hr_employee'
    )
    employee_id = models.CharField(max_length=30, unique=True, blank=True)
    photo = models.ImageField(upload_to='hr/employees/', null=True, blank=True)
    full_name = models.CharField(max_length=200)
    father_name = models.CharField(max_length=200, blank=True)
    mother_name = models.CharField(max_length=200, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES, default='MALE')
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    present_address = models.TextField(blank=True)
    permanent_address = models.TextField(blank=True)
    nid_number = models.CharField(max_length=50, blank=True)
    emergency_contact = models.CharField(max_length=150, blank=True)

    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name='employees')
    designation = models.ForeignKey(Designation, on_delete=models.PROTECT, related_name='employees')
    grade = models.ForeignKey(EmployeeGrade, on_delete=models.SET_NULL, null=True, blank=True, related_name='employees')
    shift = models.ForeignKey(Shift, on_delete=models.SET_NULL, null=True, blank=True, related_name='employees')
    reporting_manager = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True, related_name='subordinates'
    )
    employment_type = models.CharField(max_length=20, choices=EMPLOYMENT_TYPE_CHOICES, default='PERMANENT')
    joining_date = models.DateField(default=timezone.localdate)
    probation_date = models.DateField(null=True, blank=True)
    confirmation_date = models.DateField(null=True, blank=True)

    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    salary_structure = models.ForeignKey(
        'SalaryStructure', on_delete=models.SET_NULL, null=True, blank=True, related_name='employees'
    )
    bank_name = models.CharField(max_length=120, blank=True)
    bank_account_no = models.CharField(max_length=80, blank=True)
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD_CHOICES, default='BANK')

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ACTIVE')
    is_archived = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='archived_employees'
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['employee_id']

    def save(self, *args, **kwargs):
        if not self.employee_id:
            cfg = HRConfiguration.get_solo()
            prefix = cfg.employee_id_prefix or 'BSK-EMP'
            self.employee_id = _generate_hr_code(Employee, 'employee_id', prefix, pad=4)
        if self.is_archived:
            self.status = 'ARCHIVED'
        elif self.status == 'ARCHIVED':
            self.status = 'ACTIVE'
        if self.photo:
            convert_image_to_webp(self.photo, quality=82, max_size=(800, 800))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.employee_id} - {self.full_name}"


class EmployeeDocument(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='documents')
    title = models.CharField(max_length=150)
    document_file = models.FileField(upload_to='hr/documents/')
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"{self.employee.employee_id} - {self.title}"


class EmployeeHistory(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='history_logs')
    action = models.CharField(max_length=80)
    details = models.TextField(blank=True)
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class ProfileChangeRequest(models.Model):
    STATUS_CHOICES = [('PENDING', 'Pending'), ('APPROVED', 'Approved'), ('REJECTED', 'Rejected')]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='profile_requests')
    field_name = models.CharField(max_length=80)
    old_value = models.TextField(blank=True)
    new_value = models.TextField()
    reason = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    remarks = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


# =====================================================================
# 3. ATTENDANCE & LEAVE MANAGEMENT
# =====================================================================

class AttendanceRecord(models.Model):
    STATUS_CHOICES = [
        ('PRESENT', 'Present'),
        ('ABSENT', 'Absent'),
        ('HALF_DAY', 'Half Day'),
        ('LEAVE', 'Leave'),
        ('WEEKLY_OFF', 'Weekly Off'),
        ('PUBLIC_HOLIDAY', 'Public Holiday'),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='attendances')
    date = models.DateField(default=timezone.localdate)
    shift = models.ForeignKey(Shift, on_delete=models.SET_NULL, null=True, blank=True)
    check_in = models.TimeField(null=True, blank=True)
    check_out = models.TimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PRESENT')
    is_late = models.BooleanField(default=False)
    late_minutes = models.PositiveIntegerField(default=0)
    early_leave_minutes = models.PositiveIntegerField(default=0)
    working_hours = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))
    actual_ot_minutes = models.PositiveIntegerField(default=0)
    missing_checkout = models.BooleanField(default=False)
    remarks = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('employee', 'date')
        ordering = ['-date', 'employee__employee_id']

    def save(self, *args, **kwargs):
        from datetime import datetime

        active_shift = self.shift or self.employee.shift
        self.missing_checkout = bool(self.check_in and not self.check_out and self.status == 'PRESENT')
        if self.check_in and active_shift and self.status == 'PRESENT':
            dt_in = datetime.combine(self.date, self.check_in)
            dt_start = datetime.combine(self.date, active_shift.start_time)
            diff_late = int((dt_in - dt_start).total_seconds() // 60)
            if diff_late > active_shift.grace_minutes:
                self.is_late = True
                self.late_minutes = diff_late
            else:
                self.is_late = False
                self.late_minutes = 0
        if self.check_in and self.check_out:
            dt_in = datetime.combine(self.date, self.check_in)
            dt_out = datetime.combine(self.date, self.check_out)
            if dt_out > dt_in:
                hrs = Decimal(str((dt_out - dt_in).total_seconds() / 3600)).quantize(Decimal('0.01'))
                self.working_hours = hrs
                if active_shift:
                    dt_end = datetime.combine(self.date, active_shift.end_time)
                    ot_mins = int((dt_out - dt_end).total_seconds() // 60)
                    self.actual_ot_minutes = max(0, ot_mins)
                    early_mins = int((dt_end - dt_out).total_seconds() // 60)
                    self.early_leave_minutes = max(0, early_mins)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.employee.employee_id} - {self.date} ({self.status})"


class AttendanceCorrection(models.Model):
    STATUS_CHOICES = [('PENDING', 'Pending'), ('APPROVED', 'Approved'), ('REJECTED', 'Rejected')]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='attendance_corrections')
    date = models.DateField()
    requested_check_in = models.TimeField(null=True, blank=True)
    requested_check_out = models.TimeField(null=True, blank=True)
    reason = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    remarks = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class LeaveType(models.Model):
    name = models.CharField(max_length=80, unique=True)
    code = models.CharField(max_length=15, unique=True)
    annual_quota = models.PositiveIntegerField(default=10)
    is_paid = models.BooleanField(default=True)
    color = models.CharField(max_length=20, default='#4F46E5')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    @classmethod
    def ensure_defaults(cls):
        defaults = [
            ('Casual Leave', 'CL', 10, True, '#4F46E5'),
            ('Sick Leave', 'SL', 14, True, '#DC2626'),
            ('Annual Leave', 'AL', 15, True, '#059669'),
            ('Earned Leave', 'EL', 12, True, '#0284C7'),
            ('Maternity Leave', 'ML', 112, True, '#DB2777'),
            ('Unpaid Leave', 'UL', 30, False, '#D97706'),
        ]
        for name, code, quota, paid, color in defaults:
            cls.objects.get_or_create(
                code=code, defaults={'name': name, 'annual_quota': quota, 'is_paid': paid, 'color': color}
            )

    def __str__(self):
        return f"{self.name} ({self.code})"


class LeaveBalance(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='leave_balances')
    leave_type = models.ForeignKey(LeaveType, on_delete=models.CASCADE)
    year = models.PositiveIntegerField(default=2026)
    allocated_days = models.DecimalField(max_digits=6, decimal_places=1, default=Decimal('0.0'))
    used_days = models.DecimalField(max_digits=6, decimal_places=1, default=Decimal('0.0'))

    class Meta:
        unique_together = ('employee', 'leave_type', 'year')

    @property
    def remaining_days(self):
        return max(Decimal('0.0'), self.allocated_days - self.used_days)


class LeaveApplication(models.Model):
    STATUS_CHOICES = [
        ('PENDING_MANAGER', 'Pending Manager Review'),
        ('PENDING_HR', 'Pending HR Approval'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
        ('CANCELLED', 'Cancelled'),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='leave_applications')
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT)
    start_date = models.DateField()
    end_date = models.DateField()
    total_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('1.0'))
    reason = models.TextField()
    status = models.CharField(max_length=25, choices=STATUS_CHOICES, default='PENDING_MANAGER')
    manager_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='mgr_approved_leaves'
    )
    hr_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='hr_approved_leaves'
    )
    remarks = models.CharField(max_length=255, blank=True)
    applied_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-applied_at']

    def save(self, *args, **kwargs):
        if self.start_date and self.end_date and self.end_date >= self.start_date:
            self.total_days = Decimal((self.end_date - self.start_date).days + 1)
        super().save(*args, **kwargs)


# =====================================================================
# 4. ODOO-STYLE CALENDAR EVENTS & NOTIFICATIONS
# =====================================================================

class HREvent(models.Model):
    EVENT_TYPE_CHOICES = [
        ('TRAINING', 'Training'),
        ('MEETING', 'Meeting'),
        ('COMPANY_EVENT', 'Company Event'),
        ('SHIFT_SCHEDULE', 'Shift Schedule'),
        ('OTHER', 'Other HR Event'),
    ]

    title = models.CharField(max_length=200)
    event_type = models.CharField(max_length=25, choices=EVENT_TYPE_CHOICES, default='COMPANY_EVENT')
    start_date = models.DateField()
    end_date = models.DateField()
    department = models.ForeignKey(Department, on_delete=models.SET_NULL, null=True, blank=True)
    employee = models.ForeignKey(Employee, on_delete=models.SET_NULL, null=True, blank=True)
    color = models.CharField(max_length=20, default='#0284C7')
    description = models.TextField(blank=True)
    is_cancelled = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['start_date']


class HRNotification(models.Model):
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='hr_notifications')
    title = models.CharField(max_length=160)
    message = models.TextField()
    link = models.CharField(max_length=200, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


# =====================================================================
# 5. PERFORMANCE (KPI), OVERTIME & INCENTIVES
# =====================================================================

class KPIConfig(models.Model):
    MEASUREMENT_CHOICES = [
        ('HIGHER_BETTER', 'Higher is Better'),
        ('LOWER_BETTER', 'Lower is Better'),
    ]
    PERIOD_CHOICES = [('MONTHLY', 'Monthly'), ('QUARTERLY', 'Quarterly'), ('YEARLY', 'Yearly')]

    code = models.CharField(max_length=25, unique=True, blank=True)
    name = models.CharField(max_length=160)
    category = models.CharField(max_length=80, default='Operational')
    department = models.ForeignKey(Department, on_delete=models.SET_NULL, null=True, blank=True)
    designation = models.ForeignKey(Designation, on_delete=models.SET_NULL, null=True, blank=True)
    grade = models.ForeignKey(EmployeeGrade, on_delete=models.SET_NULL, null=True, blank=True)
    measurement_type = models.CharField(max_length=20, choices=MEASUREMENT_CHOICES, default='HIGHER_BETTER')
    target_value = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('100.00'))
    weight_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('25.00'))
    evaluation_period = models.CharField(max_length=20, choices=PERIOD_CHOICES, default='MONTHLY')
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def save(self, *args, **kwargs):
        if not self.code:
            self.code = _generate_hr_code(KPIConfig, 'code', 'KPI', pad=3)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.code} - {self.name} ({self.weight_pct}%)"


class KPIEvaluation(models.Model):
    STATUS_CHOICES = [
        ('SUBMITTED', 'Submitted'),
        ('MANAGER_REVIEWED', 'Manager Reviewed'),
        ('APPROVED', 'HR Approved'),
        ('REJECTED', 'Rejected'),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='kpi_evaluations')
    kpi = models.ForeignKey(KPIConfig, on_delete=models.PROTECT)
    period_label = models.CharField(max_length=30)
    target_value = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('100.00'))
    actual_value = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    achievement_pct = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal('0.00'))
    kpi_score = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    weight_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))
    weighted_score = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    performance_grade = models.CharField(max_length=10, blank=True)
    evaluator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='given_kpis'
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_kpis'
    )
    status = models.CharField(max_length=25, choices=STATUS_CHOICES, default='SUBMITTED')
    remarks = models.CharField(max_length=255, blank=True)
    evaluated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('employee', 'kpi', 'period_label')
        ordering = ['-evaluated_at']

    def save(self, *args, **kwargs):
        if self.target_value > 0:
            if self.kpi.measurement_type == 'LOWER_BETTER':
                ach = (
                    (self.target_value / self.actual_value * Decimal('100'))
                    if self.actual_value > 0
                    else Decimal('100')
                )
            else:
                ach = (self.actual_value / self.target_value) * Decimal('100')
            self.achievement_pct = min(Decimal('150.00'), ach.quantize(Decimal('0.01')))
        self.kpi_score = min(Decimal('100.00'), self.achievement_pct)
        self.weight_pct = self.kpi.weight_pct
        self.weighted_score = (self.kpi_score * self.weight_pct / Decimal('100')).quantize(Decimal('0.01'))
        if self.kpi_score >= 90:
            self.performance_grade = 'A+'
        elif self.kpi_score >= 80:
            self.performance_grade = 'A'
        elif self.kpi_score >= 70:
            self.performance_grade = 'B'
        elif self.kpi_score >= 60:
            self.performance_grade = 'C'
        else:
            self.performance_grade = 'D'
        super().save(*args, **kwargs)


class OvertimeRecord(models.Model):
    OT_TYPE_CHOICES = [
        ('REGULAR', 'Regular Day OT'),
        ('WEEKLY_HOLIDAY', 'Weekly Holiday OT'),
        ('PUBLIC_HOLIDAY', 'Public Holiday OT'),
    ]
    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='overtime_records')
    ot_date = models.DateField()
    ot_type = models.CharField(max_length=20, choices=OT_TYPE_CHOICES, default='REGULAR')
    actual_ot_minutes = models.PositiveIntegerField(default=0)
    approved_ot_minutes = models.PositiveIntegerField(default=0)
    payable_ot_hours = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    ot_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    ot_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    excess_ot_minutes = models.PositiveIntegerField(default=0)
    excess_ot_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    remarks = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('employee', 'ot_date', 'ot_type')
        ordering = ['-ot_date']

    def save(self, *args, **kwargs):
        self.payable_ot_hours = (Decimal(self.approved_ot_minutes) / Decimal('60')).quantize(Decimal('0.01'))
        if self.ot_amount == Decimal('0.00') and self.ot_rate > 0:
            self.ot_amount = (self.payable_ot_hours * Decimal(self.ot_rate)).quantize(Decimal('0.01'))
        super().save(*args, **kwargs)


class IncentiveRule(models.Model):
    INCENTIVE_TYPES = [
        ('PERFECT_ATTENDANCE', 'Perfect Attendance Incentive'),
        ('KPI', 'KPI-Based Incentive'),
        ('PRODUCTION', 'Production Incentive'),
        ('TARGET', 'Target Achievement Incentive'),
        ('QUALITY', 'Quality Incentive'),
        ('SPECIAL', 'Special Incentive'),
    ]
    CALC_MODES = [('FIXED', 'Fixed Amount'), ('PERCENTAGE', 'Percentage of Basic'), ('PER_UNIT', 'Per Unit')]

    name = models.CharField(max_length=150)
    incentive_type = models.CharField(max_length=25, choices=INCENTIVE_TYPES)
    calc_mode = models.CharField(max_length=15, choices=CALC_MODES, default='FIXED')
    amount_or_rate = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    min_target = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    max_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    effective_date = models.DateField(default=timezone.localdate)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']


class IncentiveRecord(models.Model):
    STATUS_CHOICES = [('PENDING', 'Pending HR Approval'), ('APPROVED', 'Approved'), ('REJECTED', 'Rejected')]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='incentives')
    incentive_type = models.CharField(max_length=25, choices=IncentiveRule.INCENTIVE_TYPES)
    payroll_month = models.CharField(max_length=7)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    source_reference = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    remarks = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class BonusRecord(models.Model):
    STATUS_CHOICES = [('PENDING', 'Pending'), ('APPROVED', 'Approved'), ('REJECTED', 'Rejected')]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='bonuses')
    title = models.CharField(max_length=120)
    payroll_month = models.CharField(max_length=7)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


# =====================================================================
# 6. SALARY STRUCTURE, LOAN/ADVANCE & LOCKED PAYROLL
# =====================================================================

class SalaryHead(models.Model):
    HEAD_TYPES = [('EARNING', 'Earning'), ('DEDUCTION', 'Deduction')]
    CALC_TYPES = [('FIXED', 'Fixed'), ('PERCENT_BASIC', '% of Basic')]

    name = models.CharField(max_length=100, unique=True)
    head_type = models.CharField(max_length=15, choices=HEAD_TYPES, default='EARNING')
    calc_type = models.CharField(max_length=15, choices=CALC_TYPES, default='FIXED')
    default_value = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['head_type', 'name']

    @classmethod
    def ensure_defaults(cls):
        defaults = [
            ('House Rent', 'EARNING', 'PERCENT_BASIC', Decimal('50.00')),
            ('Medical Allowance', 'EARNING', 'FIXED', Decimal('1500.00')),
            ('Conveyance', 'EARNING', 'FIXED', Decimal('1000.00')),
            ('Food Allowance', 'EARNING', 'FIXED', Decimal('1200.00')),
            ('Other Deduction', 'DEDUCTION', 'FIXED', Decimal('0.00')),
        ]
        for name, ht, ct, val in defaults:
            cls.objects.get_or_create(name=name, defaults={'head_type': ht, 'calc_type': ct, 'default_value': val})


class SalaryStructure(models.Model):
    name = models.CharField(max_length=120, unique=True)
    department = models.ForeignKey(Department, on_delete=models.SET_NULL, null=True, blank=True)
    designation = models.ForeignKey(Designation, on_delete=models.SET_NULL, null=True, blank=True)
    grade = models.ForeignKey(EmployeeGrade, on_delete=models.SET_NULL, null=True, blank=True)
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    house_rent_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('50.00'))
    medical_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('1500.00'))
    conveyance_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('1000.00'))
    food_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('1200.00'))
    other_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    perfect_attendance_bonus = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('1000.00'))
    effective_date = models.DateField(default=timezone.localdate)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class EmployeeSalaryRevision(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='salary_revisions')
    old_basic = models.DecimalField(max_digits=12, decimal_places=2)
    new_basic = models.DecimalField(max_digits=12, decimal_places=2)
    effective_date = models.DateField(default=timezone.localdate)
    reason = models.CharField(max_length=255, blank=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-effective_date']


class LoanAdvance(models.Model):
    TYPES = [('LOAN', 'Employee Loan'), ('ADVANCE', 'Salary Advance')]
    STATUS_CHOICES = [('PENDING', 'Pending'), ('APPROVED', 'Approved'), ('REJECTED', 'Rejected'), ('CLOSED', 'Closed')]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='loans_advances')
    record_type = models.CharField(max_length=15, choices=TYPES, default='ADVANCE')
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    monthly_installment = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    remaining_balance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    application_date = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    remarks = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if self.pk is None and self.remaining_balance == Decimal('0.00'):
            self.remaining_balance = self.total_amount
        super().save(*args, **kwargs)


class PayrollRun(models.Model):
    STATUS_CHOICES = [
        ('DRAFT', 'Generated / Draft'),
        ('REVIEWED', 'Reviewed'),
        ('APPROVED', 'Approved'),
        ('CONFIRMED', 'Confirmed & Locked'),
        ('PAID', 'Paid'),
    ]

    payroll_month = models.CharField(max_length=7)
    department = models.ForeignKey(Department, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='DRAFT')
    total_gross = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal('0.00'))
    total_net = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal('0.00'))
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='generated_payrolls'
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='confirmed_payrolls'
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-payroll_month', '-created_at']

    def __str__(self):
        dept = self.department.name if self.department else 'All Departments'
        return f"Payroll {self.payroll_month} ({dept})"


class PayrollItem(models.Model):
    payroll_run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name='items')
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='payroll_items')
    payroll_month = models.CharField(max_length=7)

    working_days = models.PositiveIntegerField(default=26)
    present_days = models.PositiveIntegerField(default=0)
    paid_leave_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'))
    unpaid_leave_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'))

    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    allowances = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    approved_ot_hours = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    ot_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    incentive_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    bonus_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))

    loan_deduction = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    advance_deduction = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    unpaid_leave_deduction = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    other_deduction = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))

    gross_salary = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    net_salary = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    payment_method = models.CharField(max_length=20, default='BANK')
    payment_reference = models.CharField(max_length=100, blank=True)
    is_paid = models.BooleanField(default=False)
    paid_date = models.DateField(null=True, blank=True)
    is_locked = models.BooleanField(default=False)

    class Meta:
        unique_together = ('employee', 'payroll_month')
        ordering = ['employee__employee_id']

    def save(self, *args, **kwargs):
        self.gross_salary = (
            Decimal(self.basic_salary)
            + Decimal(self.allowances)
            + Decimal(self.ot_amount)
            + Decimal(self.incentive_amount)
            + Decimal(self.bonus_amount)
        ).quantize(Decimal('0.01'))
        total_ded = (
            Decimal(self.loan_deduction)
            + Decimal(self.advance_deduction)
            + Decimal(self.unpaid_leave_deduction)
            + Decimal(self.other_deduction)
        ).quantize(Decimal('0.01'))
        self.net_salary = max(Decimal('0.00'), (self.gross_salary - total_ded).quantize(Decimal('0.01')))
        super().save(*args, **kwargs)


class PayrollAdjustment(models.Model):
    """Adjustments for Confirmed/Locked Payroll without mutating historical locked rows."""

    payroll_item = models.ForeignKey(PayrollItem, on_delete=models.PROTECT, related_name='adjustments')
    adjustment_amount = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=255)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


# =====================================================================
# 7. EXCEL IMPORT HISTORY & OT RATE CONFIG
# =====================================================================

class HRExcelImportLog(models.Model):
    module_name = models.CharField(max_length=60)
    file_name = models.CharField(max_length=200)
    import_mode = models.CharField(max_length=30, default='NEW_ONLY')
    total_rows = models.PositiveIntegerField(default=0)
    success_rows = models.PositiveIntegerField(default=0)
    failed_rows = models.PositiveIntegerField(default=0)
    duplicate_rows = models.PositiveIntegerField(default=0)
    error_summary = models.TextField(blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_at']


class OTRateConfig(models.Model):
    department = models.ForeignKey(Department, on_delete=models.CASCADE, null=True, blank=True, related_name='ot_rate_configs')
    designation = models.ForeignKey(Designation, on_delete=models.CASCADE, null=True, blank=True, related_name='ot_rate_configs')
    grade = models.ForeignKey(EmployeeGrade, on_delete=models.CASCADE, null=True, blank=True, related_name='ot_rate_configs')
    rate_1_hour = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('100.00'))
    rate_2_hour = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('200.00'))
    extra_hour_rates = models.JSONField(default=dict, blank=True)
    daily_ot_limit_hours = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('2.00'))
    excess_hourly_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('120.00'))
    incentive_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('1000.00'))
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['department__name', 'designation__name', 'grade__code']

    @property
    def hour_tiers_list(self):
        tiers = [
            (1, self.rate_1_hour),
            (2, self.rate_2_hour),
        ]
        if isinstance(self.extra_hour_rates, dict):
            for k in sorted(self.extra_hour_rates.keys(), key=lambda x: int(x) if str(x).isdigit() else 999):
                if str(k).isdigit() and int(k) >= 3:
                    tiers.append((int(k), Decimal(str(self.extra_hour_rates[k]))))
        return tiers

    def __str__(self):
        d_name = self.designation.name if self.designation else 'Any'
        g_code = self.grade.name if self.grade else 'Any'
        return f"{d_name} - {g_code}"


# =====================================================================
# BACKWARD-COMPATIBILITY ALIASES (FOR EXISTING ACCOUNTING APP)
# =====================================================================
SalaryGrade = EmployeeGrade
Payslip = PayrollItem