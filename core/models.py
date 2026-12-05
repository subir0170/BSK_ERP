from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.signing import BadSignature, Signer
from django.db import models
from .image_utils import convert_image_to_webp

User = get_user_model()


class Country(models.Model):
    name = models.CharField(max_length=100, unique=True, db_index=True)
    code = models.CharField(max_length=10, unique=True, db_index=True, help_text="ISO Code e.g. BD, US, CN")
    phone_code = models.CharField(max_length=15, blank=True, help_text="e.g. +880")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "Countries"
        ordering = ['name']

    def __str__(self):
        return f"{self.name} ({self.code})"


class Currency(models.Model):
    name = models.CharField(max_length=100, db_index=True)
    code = models.CharField(max_length=10, unique=True, db_index=True, help_text="e.g. BDT, USD, EUR")
    symbol = models.CharField(max_length=10, default='৳')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "Currencies"
        ordering = ['code']

    def __str__(self):
        return f"{self.code} - {self.name} ({self.symbol})"


class Company(models.Model):
    name = models.CharField(max_length=200)
    legal_name = models.CharField(max_length=255, blank=True)
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    tax_id = models.CharField(max_length=100, blank=True)
    logo = models.ImageField(upload_to='company/logos/', null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "Companies"

    def save(self, *args, **kwargs):
        if self.logo:
            convert_image_to_webp(self.logo, quality=85, max_size=(600, 600))
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class GlobalSetting(models.Model):
    country = models.ForeignKey(Country, on_delete=models.SET_NULL, null=True, blank=True, related_name='global_settings')
    currency = models.ForeignKey(Currency, on_delete=models.SET_NULL, null=True, blank=True, related_name='global_settings')
    default_country = models.CharField(max_length=100, default='Bangladesh')
    default_currency = models.CharField(max_length=10, default='BDT')
    currency_symbol = models.CharField(max_length=10, default='৳')
    timezone = models.CharField(max_length=100, default='Asia/Dhaka')
    require_sample_approval_default = models.BooleanField(
        default=True,
        help_text="Default requirement for client sample approval before mass production."
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Global Settings ({self.default_currency} / {self.default_country})"


class IDSequence(models.Model):
    code = models.CharField(max_length=30, unique=True, db_index=True)
    prefix = models.CharField(max_length=20)
    include_year = models.BooleanField(default=False)
    padding = models.PositiveIntegerField(default=5)
    last_number = models.PositiveIntegerField(default=0)
    last_year = models.PositiveIntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.code} (Prefix: {self.prefix}, Last: {self.last_number})"


class AuditLog(models.Model):
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='core_audit_logs')
    action = models.CharField(max_length=50, db_index=True)
    model_name = models.CharField(max_length=100, db_index=True)
    object_id = models.CharField(max_length=100, db_index=True)
    object_repr = models.CharField(max_length=255, blank=True)
    changes = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.action} - {self.model_name} ({self.object_id})"


MODULE_PERMISSION_CHOICES = [
    ('dashboard', 'Dashboard'),
    ('sales', 'Sales & Design'),
    ('procurement', 'Procurement'),
    ('inventory', 'Inventory'),
    ('manufacturing', 'Manufacturing'),
    ('import_shipment', 'Import & Shipment'),
    ('accounting', 'Accounting & Finance'),
    ('hrm', 'HRM & Payroll'),
    ('user_role', 'User & Role Management'),
    ('audit_log', 'Audit Log'),
    ('settings', 'System Settings'),
]


class Role(models.Model):
    """Dynamic ERP Role with Module Access, Action Rights & Hierarchical User Creation."""

    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)

    allowed_modules = models.JSONField(default=list, blank=True)

    can_view = models.BooleanField(default=True)
    can_edit = models.BooleanField(default=False)
    can_archive = models.BooleanField(default=False)
    can_export = models.BooleanField(default=False)

    can_manage_users = models.BooleanField(default=False)
    creatable_roles = models.ManyToManyField(
        'self',
        symmetrical=False,
        blank=True,
        related_name='created_by_roles',
        help_text='Roles that a user with this role is allowed to create or archive.',
    )

    is_system = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def has_module(self, app_slug):
        if not self.is_active:
            return False
        if not app_slug:
            return True
        mods = self.allowed_modules or []
        return '*' in mods or app_slug in mods

    def __str__(self):
        return self.name

    @classmethod
    def ensure_defaults(cls):
        all_mods = [k for k, _ in MODULE_PERMISSION_CHOICES]
        op_mods = ['dashboard', 'sales', 'procurement', 'inventory', 'manufacturing', 'import_shipment']

        presets = [
            {
                'code': 'super_admin',
                'name': 'Super Admin',
                'description': 'Full access to all ERP modules, roles, users, and system settings.',
                'allowed_modules': all_mods,
                'can_view': True,
                'can_edit': True,
                'can_archive': True,
                'can_export': True,
                'can_manage_users': True,
                'is_system': True,
            },
            {
                'code': 'admin',
                'name': 'Admin',
                'description': 'Administrative access to ERP modules, users, and roles.',
                'allowed_modules': all_mods,
                'can_view': True,
                'can_edit': True,
                'can_archive': True,
                'can_export': True,
                'can_manage_users': True,
                'is_system': True,
            },
            {
                'code': 'manager',
                'name': 'Department Manager',
                'description': 'Manages operational/floor workflows and can add/archive assigned HR or team users.',
                'allowed_modules': op_mods + ['hrm'],
                'can_view': True,
                'can_edit': True,
                'can_archive': True,
                'can_export': True,
                'can_manage_users': True,
                'is_system': True,
            },
            {
                'code': 'hr_manager',
                'name': 'HR & Payroll Manager',
                'description': 'Full HRM & Payroll control; can add or archive employee accounts.',
                'allowed_modules': ['dashboard', 'hrm'],
                'can_view': True,
                'can_edit': True,
                'can_archive': True,
                'can_export': True,
                'can_manage_users': True,
                'is_system': True,
            },
            {
                'code': 'accountant',
                'name': 'Accountant',
                'description': 'Full Accounting & Finance access with financial reporting & export.',
                'allowed_modules': ['dashboard', 'accounting'],
                'can_view': True,
                'can_edit': True,
                'can_archive': False,
                'can_export': True,
                'can_manage_users': False,
                'is_system': True,
            },
            {
                'code': 'employee',
                'name': 'Employee (Self-Service)',
                'description': 'Standard staff access for HRM self-service portal & personal records.',
                'allowed_modules': ['hrm'],
                'can_view': True,
                'can_edit': False,
                'can_archive': False,
                'can_export': False,
                'can_manage_users': False,
                'is_system': True,
            },
        ]

        created_map = {}
        for p in presets:
            defaults = {k: v for k, v in p.items() if k != 'code'}
            obj, _ = cls.objects.get_or_create(code=p['code'], defaults=defaults)
            if obj.is_system and not obj.allowed_modules:
                obj.allowed_modules = p['allowed_modules']
                obj.save(update_fields=['allowed_modules'])
            created_map[p['code']] = obj

        sa = created_map.get('super_admin')
        adm = created_map.get('admin')
        mgr = created_map.get('manager')
        hr = created_map.get('hr_manager')
        emp = created_map.get('employee')

        if sa:
            sa.creatable_roles.set(cls.objects.all())
        if adm:
            adm.creatable_roles.set(cls.objects.exclude(code='super_admin'))
        if mgr:
            targets = [r for r in (hr, emp) if r is not None]
            if targets:
                mgr.creatable_roles.set(targets)
        if hr and emp:
            hr.creatable_roles.set([emp])

        return created_map


class UserProfile(models.Model):
    """Links Django User with ERP Role, Department, Phone & Archive Status."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='erp_profile',
    )
    role = models.ForeignKey(
        Role,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='user_profiles',
    )
    department = models.ForeignKey(
        'hrm.Department',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='user_profiles',
    )
    phone = models.CharField(max_length=30, blank=True)
    is_archived = models.BooleanField(default=False, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_erp_profiles',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        r_name = self.role.name if self.role else 'No Role'
        return f"{self.user.username} ({r_name})"


class SystemMailSettings(models.Model):
    """Super-Admin-only SMTP credentials for sending system/credential emails."""

    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='system_mail_settings',
        null=True,
        blank=True,
    )
    host = models.CharField(max_length=150, default='smtp.gmail.com')
    port = models.PositiveIntegerField(default=587)
    use_tls = models.BooleanField(default=True)
    use_ssl = models.BooleanField(default=False)
    sender_email = models.EmailField(max_length=255, blank=True, default='')
    encrypted_app_password = models.TextField(blank=True, default='')
    from_display_name = models.CharField(max_length=120, blank=True, default='BSK Bag ERP')
    is_active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_mail_settings',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'System Mail Settings'
        verbose_name_plural = 'System Mail Settings'

    def __str__(self):
        return f"System Mail ({self.sender_email or 'Not Configured'})"

    def set_app_password(self, raw_password):
        raw = (raw_password or '').strip()
        if not raw:
            return
        signer = Signer(salt='bsk.erp.smtp.app_password')
        self.encrypted_app_password = signer.sign(raw)

    def get_app_password(self):
        token = (self.encrypted_app_password or '').strip()
        if not token:
            return ''
        signer = Signer(salt='bsk.erp.smtp.app_password')
        try:
            return signer.unsign(token)
        except BadSignature:
            return ''

    @property
    def has_app_password(self):
        return bool((self.encrypted_app_password or '').strip())

    @classmethod
    def get_solo(cls):
        obj = cls.objects.order_by('id').first()
        if obj:
            return obj
        return cls.objects.create(
            host='smtp.gmail.com',
            port=587,
            use_tls=True,
            use_ssl=False,
            from_display_name='BSK Bag ERP',
            is_active=True,
        )


class SubscriptionBillingConfig(models.Model):
    """Super Admin manages monthly fee, due date window (e.g. 5-10), and Bank/bKash/Nagad info."""
    company_name = models.CharField(max_length=200, default='BSK Bag Manufacturing Ltd.')
    monthly_fee = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    due_day_start = models.PositiveSmallIntegerField(default=5)
    due_day_end = models.PositiveSmallIntegerField(default=10)
    currency_symbol = models.CharField(max_length=10, default='৳')
    payment_instructions = models.TextField(
        blank=True,
        default='',
        help_text='Bank Account, bKash, Nagad, Rocket numbers and payment instructions for Admin.',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_billing_configs',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Subscription Billing Config'
        verbose_name_plural = 'Subscription Billing Configs'

    def __str__(self):
        return f"Billing Config ({self.currency_symbol}{self.monthly_fee}/month)"

    @classmethod
    def get_solo(cls):
        obj = cls.objects.order_by('id').first()
        if obj:
            return obj
        return cls.objects.create(
            company_name='BSK Bag Manufacturing Ltd.',
            monthly_fee=0,
            due_day_start=5,
            due_day_end=10,
            currency_symbol='৳',
            payment_instructions=(
                "bKash (Personal/Merchant): 01XXXXXXXXX\n"
                "Nagad: 01XXXXXXXXX\n"
                "Bank: Example Bank Ltd. | A/C Name: Your Name | A/C No: XXXXXXXXXX"
            ),
        )


class BillingNotice(models.Model):
    """Notices sent by Super Admin to Admin (triggers Auto-Popup for Admin)."""
    title = models.CharField(max_length=200)
    message = models.TextField()
    is_active = models.BooleanField(default=True, db_index=True)
    is_acknowledged = models.BooleanField(default=False, db_index=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='acknowledged_billing_notices',
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_billing_notices',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.title


class BillingTransaction(models.Model):
    """Tracks Due additions and Confirmed Payments with automatic Invoice Number."""
    ENTRY_TYPE_CHOICES = [
        ('DUE', 'Monthly Due / Charge'),
        ('PAYMENT', 'Confirmed Payment'),
    ]

    invoice_number = models.CharField(max_length=40, unique=True, db_index=True)
    entry_type = models.CharField(max_length=10, choices=ENTRY_TYPE_CHOICES, db_index=True)
    billing_month = models.CharField(max_length=50, help_text='e.g. December 2026')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_method = models.CharField(max_length=80, blank=True, default='', help_text='e.g. bKash, Nagad, Bank Transfer')
    reference_note = models.CharField(max_length=255, blank=True, default='', help_text='TrxID / Note')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_billing_transactions',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"{self.invoice_number} ({self.entry_type} - {self.amount})"