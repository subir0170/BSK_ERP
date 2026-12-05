import logging
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from hrm.models import Department, Employee
from .mail_service import send_erp_html_email
from .models import Company, MODULE_PERMISSION_CHOICES, Role, SystemMailSettings, UserProfile
from .permissions import (
    can_user_manage_target_profile,
    erp_access_required,
    get_creatable_roles_queryset,
    get_or_create_user_profile,
    has_module_permission,
    is_super_admin_user,
)
from .services import log_audit

logger = logging.getLogger(__name__)
User = get_user_model()


def _resolve_safe_redirect_url(raw_next, fallback_url):
    """Safely normalize redirect target so query strings like '?tab=users' never hit reverse()."""
    next_val = (raw_next or '').strip()
    if not next_val:
        return fallback_url
    if next_val.startswith('/'):
        return next_val
    if next_val.startswith('?'):
        base_url = fallback_url.split('?', 1)[0]
        return f"{base_url}{next_val}"
    return fallback_url


def _safe_log_audit(request, action, model_name, object_id, object_repr):
    """Call core.services.log_audit safely across varying project signatures."""
    try:
        log_audit(request.user, action, model_name, str(object_id), str(object_repr))
    except TypeError:
        try:
            log_audit(
                user=request.user,
                action=action,
                model_name=model_name,
                object_id=str(object_id),
                object_repr=str(object_repr),
            )
        except Exception as exc:
            logger.warning("Audit log skipped: %s", exc)
    except Exception as exc:
        logger.warning("Audit log skipped: %s", exc)


def _can_access_user_role_page(request):
    user = request.user
    if user.is_superuser:
        return True
    profile = get_or_create_user_profile(user)
    if not profile or profile.is_archived or not profile.role or not profile.role.is_active:
        return False
    return bool(
        profile.role.can_manage_users
        or has_module_permission(user, 'user_role')
    )


def _unique_role_code(raw_code_or_name, exclude_pk=None):
    base = slugify(raw_code_or_name or 'custom_role').replace('-', '_')[:32] or 'custom_role'
    candidate = base
    idx = 1
    while Role.objects.filter(code=candidate).exclude(pk=exclude_pk).exists():
        idx += 1
        candidate = f"{base[:27]}_{idx}"
    return candidate


def _extract_sections_and_employees():
    """Safely build section list and employee payload whether Employee has `section` or not."""
    has_section_field = any(f.name == 'section' for f in Employee._meta.fields)
    section_field_obj = Employee._meta.get_field('section') if has_section_field else None
    is_section_fk = bool(section_field_obj and getattr(section_field_obj, 'remote_field', None))

    sections_out = []
    seen_sec_keys = set()

    if is_section_fk:
        rel_model = section_field_obj.remote_field.model
        for sec in rel_model.objects.all().order_by('name'):
            key = str(sec.pk)
            if key not in seen_sec_keys:
                seen_sec_keys.add(key)
                dept_id = getattr(sec, 'department_id', '') or ''
                sections_out.append({
                    'id': key,
                    'name': str(sec.name),
                    'department_id': str(dept_id),
                })

    employees_out = []
    qs = Employee.objects.select_related('department', 'designation').all().order_by('full_name', 'id')
    if is_section_fk:
        qs = qs.select_related('section')

    for emp in qs:
        emp_name = getattr(emp, 'full_name', '') or getattr(emp, 'name', '') or str(emp)
        emp_code = getattr(emp, 'employee_id', '') or ''
        dept_id = str(getattr(emp, 'department_id', '') or '')
        dept_name = emp.department.name if getattr(emp, 'department', None) else ''
        desig_name = emp.designation.name if getattr(emp, 'designation', None) else ''
        linked_user_id = str(getattr(emp, 'user_id', '') or '')

        sec_id = ''
        sec_name = ''
        if is_section_fk and getattr(emp, 'section', None):
            sec_id = str(emp.section.pk)
            sec_name = str(emp.section.name)
        elif has_section_field:
            raw_sec = str(getattr(emp, 'section', '') or '').strip()
            if raw_sec:
                sec_id = raw_sec
                sec_name = raw_sec
                k = f"{dept_id}:{raw_sec}"
                if k not in seen_sec_keys:
                    seen_sec_keys.add(k)
                    sections_out.append({
                        'id': raw_sec,
                        'name': raw_sec,
                        'department_id': dept_id,
                    })

        employees_out.append({
            'id': str(emp.pk),
            'name': emp_name,
            'code': emp_code,
            'department_id': dept_id,
            'department_name': dept_name,
            'section_id': sec_id,
            'section_name': sec_name,
            'designation_name': desig_name,
            'phone': getattr(emp, 'phone', '') or getattr(emp, 'mobile', '') or '',
            'email': getattr(emp, 'email', '') or '',
            'linked_user_id': linked_user_id,
        })

    return sections_out, employees_out


def _link_employee_to_user(employee_id_str, user_obj, profile_obj=None):
    """Optional link between selected Employee record and Django User."""
    if not hasattr(Employee, 'user'):
        return None

    Employee.objects.filter(user=user_obj).exclude(
        pk=int(employee_id_str) if employee_id_str.isdigit() else -1
    ).update(user=None)

    if employee_id_str and employee_id_str.isdigit():
        emp = Employee.objects.filter(pk=int(employee_id_str)).first()
        if emp:
            emp.user = user_obj
            emp.save(update_fields=['user'])
            if profile_obj and not profile_obj.department_id and getattr(emp, 'department_id', None):
                profile_obj.department_id = emp.department_id
                profile_obj.save(update_fields=['department', 'updated_at'])
            return emp
    return None


def _get_company_brand_name():
    company = Company.objects.first()
    return (company.name if (company and company.name) else 'ERP').strip()


def _resolve_user_module_labels(user_obj, role_obj, custom_modules=None):
    """Return human-readable list of allowed ERP modules for informative email summary."""
    label_map = dict(MODULE_PERMISSION_CHOICES)
    all_labels = [lbl for _, lbl in MODULE_PERMISSION_CHOICES]

    if getattr(user_obj, 'is_superuser', False):
        return all_labels

    valid_codes = {k for k, _ in MODULE_PERMISSION_CHOICES}
    if isinstance(custom_modules, list) and len(custom_modules) > 0:
        if '*' in custom_modules:
            return all_labels
        return [label_map[m] for m in custom_modules if m in valid_codes]

    role_mods = list((role_obj.allowed_modules or []) if role_obj else [])
    if '*' in role_mods:
        return all_labels
    return [label_map[m] for m in role_mods if m in valid_codes]


def _build_professional_credentials_email(
    brand_name,
    full_name,
    username,
    raw_password,
    role_label,
    dept_label,
    employee_label,
    status_label,
    module_labels,
    login_url,
    provisioned_by,
    timestamp_str,
    is_new_user,
):
    """Build detailed, professional plain-text and HTML email bodies for ERP user credentials."""
    notice_type = 'NEW ACCOUNT PROVISIONING' if is_new_user else 'PASSWORD & CREDENTIAL UPDATE'
    headline = (
        f"Welcome to {brand_name} — Your Account is Ready"
        if is_new_user
        else f"{brand_name} — Your Account Password Has Been Updated"
    )
    intro_text = (
        f"Your user account on {brand_name} has been created and configured for system access. "
        "Please find below your sign-in credentials, assigned role, department details, enabled modules, "
        "and onboarding guidelines."
        if is_new_user
        else f"The password for your {brand_name} user account has been updated by an administrator. "
        "Please review your updated sign-in details, active permissions, and security guidelines below."
    )
    modules_summary = ', '.join(module_labels) if module_labels else 'Standard Dashboard Access'

    text_body = (
        f"{brand_name} — {notice_type}\n"
        f"{'=' * 64}\n"
        f"{headline}\n\n"
        f"Dear {full_name},\n\n"
        f"{intro_text}\n\n"
        f"1. ACCOUNT & ACCESS DETAILS\n"
        f"{'-' * 64}\n"
        f"  • Full Name         : {full_name}\n"
        f"  • Username          : {username}\n"
        f"  • Password          : {raw_password}\n"
        f"  • Assigned Role     : {role_label}\n"
        f"  • Department        : {dept_label}\n"
        f"  • Linked Employee   : {employee_label}\n"
        f"  • Account Status    : {status_label}\n"
        f"  • Permitted Modules : {modules_summary}\n"
        f"  • Portal Login URL  : {login_url}\n"
        f"  • Actioned By       : {provisioned_by}\n"
        f"  • Date & Time       : {timestamp_str}\n\n"
        f"2. GETTING STARTED & SECURITY GUIDELINES\n"
        f"{'-' * 64}\n"
        f"  • Sign in to the portal using the URL, username, and password provided above.\n"
        f"  • Change your password after your first login and use a strong, unique combination.\n"
        f"  • Keep your login credentials strictly confidential and never share them with others.\n"
        f"  • Sign out when using a shared computer or workstation, especially at shift end.\n"
        f"  • If you did not expect this update or notice any unusual activity, contact your system administrator immediately.\n\n"
        f"Best regards,\n"
        f"{brand_name} Administration & Support\n"
    )

    modules_html_list = "".join(
        f"<li>{escape(m_lbl)}</li>"
        for m_lbl in (module_labels or ['Standard Dashboard Access'])
    )

    html_body = (
        f"<p>Dear {escape(full_name)},</p>"
        f"<p><strong>{escape(headline)}</strong></p>"
        f"<p>{escape(intro_text)}</p>"
        f"<p><strong>Account &amp; Access Details</strong></p>"
        f"<table border=\"1\" cellpadding=\"6\" cellspacing=\"0\" style=\"border-collapse:collapse;width:100%;max-width:600px;\">"
        f"<tr><th align=\"left\">Full Name</th><td>{escape(full_name)}</td></tr>"
        f"<tr><th align=\"left\">Username</th><td><strong>{escape(username)}</strong></td></tr>"
        f"<tr><th align=\"left\">Password</th><td><strong>{escape(raw_password)}</strong></td></tr>"
        f"<tr><th align=\"left\">Assigned Role</th><td>{escape(role_label)}</td></tr>"
        f"<tr><th align=\"left\">Department</th><td>{escape(dept_label)}</td></tr>"
        f"<tr><th align=\"left\">Linked Employee</th><td>{escape(employee_label)}</td></tr>"
        f"<tr><th align=\"left\">Account Status</th><td>{escape(status_label)}</td></tr>"
        f"<tr><th align=\"left\">Actioned By</th><td>{escape(provisioned_by)}</td></tr>"
        f"<tr><th align=\"left\">Date &amp; Time</th><td>{escape(timestamp_str)}</td></tr>"
        f"<tr><th align=\"left\">Portal Login URL</th><td><a href=\"{escape(login_url)}\">{escape(login_url)}</a></td></tr>"
        f"</table>"
        f"<p><strong>Permitted Modules:</strong></p>"
        f"<ul>{modules_html_list}</ul>"
        f"<p><strong>Getting Started &amp; Security Guidelines:</strong></p>"
        f"<ul>"
        f"<li>Sign in to the portal using the URL, username, and password provided above.</li>"
        f"<li>Change your password after your first login and choose a strong, unique password.</li>"
        f"<li>Keep your login credentials strictly confidential and never share them over chat, email, or with unauthorized personnel.</li>"
        f"<li>Always sign out when using a shared computer or workstation.</li>"
        f"<li>If you did not expect this email or suspect unauthorized access, contact System Administration immediately.</li>"
        f"</ul>"
        f"<p>Best regards,<br>{escape(brand_name)} Administration &amp; Support</p>"
    )
    return text_body, html_body


def _send_user_credentials_email(
    request,
    user_obj,
    raw_password,
    role_obj,
    dept_obj=None,
    emp_obj=None,
    custom_modules=None,
    is_new_user=True,
):
    """Send detailed, professional login credentials using configured mail settings."""
    recipient = (user_obj.email or '').strip()
    if not recipient or not raw_password:
        return False, 'Missing recipient email or password.'

    try:
        login_url = request.build_absolute_uri(reverse('core:login'))
    except Exception:
        login_url = '/login/'

    brand_name = _get_company_brand_name()
    role_label = role_obj.name if role_obj else 'ERP User'
    effective_dept = dept_obj or (getattr(emp_obj, 'department', None) if emp_obj else None)
    dept_label = effective_dept.name if effective_dept else 'General / Unassigned'

    if emp_obj:
        emp_name = getattr(emp_obj, 'full_name', '') or getattr(emp_obj, 'name', '') or str(emp_obj)
        emp_code = getattr(emp_obj, 'employee_id', '') or ''
        employee_label = f"{emp_name} ({emp_code})" if emp_code else emp_name
    else:
        employee_label = 'Standalone User (Not Linked)'

    status_label = 'Active' if getattr(user_obj, 'is_active', True) else 'Inactive'
    full_name = user_obj.get_full_name() or user_obj.username
    module_labels = _resolve_user_module_labels(user_obj, role_obj, custom_modules=custom_modules)

    actor = getattr(request, 'user', None)
    if actor and getattr(actor, 'is_authenticated', False):
        provisioned_by = actor.get_full_name() or actor.get_username()
    else:
        provisioned_by = 'System Administrator'

    local_dt = timezone.localtime(timezone.now())
    timestamp_str = local_dt.strftime('%d %b %Y, %I:%M %p')

    subject = (
        f"{brand_name} — Welcome & Account Credentials ({user_obj.username})"
        if is_new_user
        else f"{brand_name} — Password Updated for {user_obj.username}"
    )

    text_body, html_body = _build_professional_credentials_email(
        brand_name=brand_name,
        full_name=full_name,
        username=user_obj.username,
        raw_password=raw_password,
        role_label=role_label,
        dept_label=dept_label,
        employee_label=employee_label,
        status_label=status_label,
        module_labels=module_labels,
        login_url=login_url,
        provisioned_by=provisioned_by,
        timestamp_str=timestamp_str,
        is_new_user=is_new_user,
    )

    try:
        sent_count = send_erp_html_email(
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            recipient_list=[recipient],
        )
        if sent_count > 0:
            return True, ''
        return False, 'Mail backend returned 0 sent messages.'
    except Exception as exc:
        logger.exception("Failed to send credentials email to %s", recipient)
        return False, str(exc)


@erp_access_required()
@require_POST
def super_admin_mail_settings_view(request):
    """Strictly restricted to Super Admin: save Sender Email & Encrypted App Password."""
    if not is_super_admin_user(request.user):
        raise PermissionDenied("Only Super Admin can view or modify system mail settings.")

    fallback_url = f"{reverse('core:user_role_management')}?tab=mail_settings"
    redirect_url = _resolve_safe_redirect_url(request.POST.get('next'), fallback_url)

    sender_email = request.POST.get('sender_email', '').strip()
    app_password = request.POST.get('app_password', '').strip()
    host = (request.POST.get('host', 'smtp.gmail.com') or 'smtp.gmail.com').strip()
    port_raw = (request.POST.get('port', '587') or '587').strip()
    brand_default = _get_company_brand_name()
    from_display_name = (request.POST.get('from_display_name', brand_default) or brand_default).strip()
    use_tls = request.POST.get('use_tls') == 'on'
    use_ssl = request.POST.get('use_ssl') == 'on'
    is_active = request.POST.get('is_active') == 'on'

    if use_ssl:
        use_tls = False

    try:
        port = int(port_raw)
        if port < 1 or port > 65535:
            raise ValueError()
    except ValueError:
        messages.error(request, 'Please enter a valid SMTP port (1–65535).')
        return redirect(redirect_url)

    if not sender_email:
        messages.error(request, 'Super Admin sender email is required.')
        return redirect(redirect_url)

    mail_cfg = SystemMailSettings.get_solo()
    if not mail_cfg.owner_id:
        mail_cfg.owner = request.user

    mail_cfg.sender_email = sender_email
    mail_cfg.host = host
    mail_cfg.port = port
    mail_cfg.from_display_name = from_display_name
    mail_cfg.use_tls = use_tls
    mail_cfg.use_ssl = use_ssl
    mail_cfg.is_active = is_active
    mail_cfg.updated_by = request.user

    if app_password:
        mail_cfg.set_app_password(app_password)
    elif not mail_cfg.has_app_password:
        messages.error(request, 'Gmail / SMTP App Password is required for initial mail configuration.')
        return redirect(redirect_url)

    mail_cfg.save()
    _safe_log_audit(request, 'UPDATE', 'SystemMailSettings', mail_cfg.id, f"SuperAdmin Mail ({mail_cfg.sender_email})")
    messages.success(request, f"Super Admin mail settings saved for {mail_cfg.sender_email}.")
    return redirect(redirect_url)


@erp_access_required()
def user_role_management_view(request):
    if not _can_access_user_role_page(request):
        messages.error(request, 'You do not have permission to access User & Role Management.')
        return redirect('core:dashboard_placeholder')

    Role.ensure_defaults()
    for u in User.objects.all():
        get_or_create_user_profile(u)

    user_is_super_admin = is_super_admin_user(request.user)
    active_subtab = request.GET.get('tab', 'users').strip()
    if active_subtab == 'mail_settings' and not user_is_super_admin:
        active_subtab = 'users'
    if active_subtab not in ('users', 'roles', 'mail_settings'):
        active_subtab = 'users'

    show_archived_users = request.GET.get('archived_users', '') == '1'
    show_archived_roles = request.GET.get('archived_roles', '') == '1'
    search_q = request.GET.get('q', '').strip()

    creatable_roles_qs = get_creatable_roles_queryset(request.user)
    creatable_role_ids = set(creatable_roles_qs.values_list('id', flat=True))

    linked_emp_map = {}
    if hasattr(Employee, 'user'):
        for emp in Employee.objects.select_related('department').filter(user__isnull=False):
            linked_emp_map[emp.user_id] = emp

    profiles_qs = (
        UserProfile.objects.select_related('user', 'role', 'department', 'created_by')
        .filter(is_archived=show_archived_users)
        .order_by('-created_at', '-id')
    )
    if search_q:
        profiles_qs = profiles_qs.filter(
            Q(user__username__icontains=search_q)
            | Q(user__first_name__icontains=search_q)
            | Q(user__last_name__icontains=search_q)
            | Q(user__email__icontains=search_q)
            | Q(phone__icontains=search_q)
            | Q(role__name__icontains=search_q)
            | Q(department__name__icontains=search_q)
        )

    profiles_list = []
    for p in profiles_qs:
        p.can_manage_this = can_user_manage_target_profile(request.user, p)
        p.is_self = (p.user_id == request.user.id)
        emp = linked_emp_map.get(p.user_id)
        p.linked_employee = emp
        p.linked_employee_id = str(emp.pk) if emp else ''
        p.linked_section_id = str(getattr(emp, 'section_id', '') or getattr(emp, 'section', '') or '') if emp else ''
        profiles_list.append(p)

    all_mod_codes = [k for k, _ in MODULE_PERMISSION_CHOICES]
    mod_label_map = dict(MODULE_PERMISSION_CHOICES)

    roles_qs = (
        Role.objects.prefetch_related('creatable_roles', 'user_profiles')
        .filter(is_active=not show_archived_roles)
        .order_by('name')
    )
    if search_q:
        roles_qs = roles_qs.filter(
            Q(name__icontains=search_q)
            | Q(code__icontains=search_q)
            | Q(description__icontains=search_q)
        )

    roles_list = []
    for r in roles_qs:
        raw_mods = list(r.allowed_modules or [])
        expanded_mods = all_mod_codes if '*' in raw_mods else [m for m in raw_mods if m in mod_label_map]
        r.expanded_modules = expanded_mods
        r.module_names = [mod_label_map[m] for m in expanded_mods]
        r.creatable_names = [cr.name for cr in r.creatable_roles.all()]
        r.creatable_id_list = list(r.creatable_roles.values_list('id', flat=True))
        r.active_user_count = r.user_profiles.filter(is_archived=False).count()
        roles_list.append(r)

    all_active_roles_list = []
    for ar in Role.objects.filter(is_active=True).order_by('name'):
        raw_ar_mods = list(ar.allowed_modules or [])
        ar.expanded_modules = all_mod_codes if '*' in raw_ar_mods else [m for m in raw_ar_mods if m in mod_label_map]
        all_active_roles_list.append(ar)

    departments = list(Department.objects.filter(is_active=True).order_by('name'))
    sections_data, employees_data = _extract_sections_and_employees()

    super_mail_settings = SystemMailSettings.get_solo() if user_is_super_admin else None

    context = {
        'active_app': 'core',
        'active_tab': 'user_role',
        'active_subtab': active_subtab,
        'is_super_admin': user_is_super_admin,
        'super_mail_settings': super_mail_settings,
        'profiles': profiles_list,
        'roles': roles_list,
        'all_active_roles': all_active_roles_list,
        'creatable_roles': list(creatable_roles_qs),
        'creatable_role_ids': creatable_role_ids,
        'departments': departments,
        'sections_data': sections_data,
        'employees_data': employees_data,
        'module_choices': MODULE_PERMISSION_CHOICES,
        'show_archived_users': show_archived_users,
        'show_archived_roles': show_archived_roles,
        'search_q': search_q,
        'total_active_users': UserProfile.objects.filter(is_archived=False).count(),
        'total_archived_users': UserProfile.objects.filter(is_archived=True).count(),
        'total_active_roles': Role.objects.filter(is_active=True).count(),
    }
    return render(request, 'core/user_role.html', context)


@erp_access_required()
@require_POST
def user_save_view(request):
    if not _can_access_user_role_page(request):
        messages.error(request, 'You do not have permission to manage users.')
        return redirect('core:dashboard_placeholder')

    fallback_url = f"{reverse('core:user_role_management')}?tab=users"
    redirect_url = _resolve_safe_redirect_url(request.POST.get('next'), fallback_url)

    profile_id = request.POST.get('profile_id', '').strip()
    username = request.POST.get('username', '').strip()
    full_name = request.POST.get('full_name', '').strip()
    email = request.POST.get('email', '').strip()
    phone = request.POST.get('phone', '').strip()
    password = request.POST.get('password', '').strip()
    role_id_str = request.POST.get('role_id', '').strip()
    dept_id_str = request.POST.get('department_id', '').strip()
    employee_id_str = request.POST.get('employee_id', '').strip()
    is_active_checked = request.POST.get('is_active') == 'on'

    if 'send_credentials_email' in request.POST:
        send_email_checked = request.POST.get('send_credentials_email') == 'on'
    else:
        send_email_checked = True

    valid_modules = {k for k, _ in MODULE_PERMISSION_CHOICES}
    selected_custom_modules = [m for m in request.POST.getlist('custom_modules') if m in valid_modules]

    if not username:
        messages.error(request, 'Username is required.')
        return redirect(redirect_url)

    creatable_qs = get_creatable_roles_queryset(request.user)
    creatable_ids = set(creatable_qs.values_list('id', flat=True))

    target_role = None
    if role_id_str.isdigit():
        target_role = Role.objects.filter(pk=int(role_id_str), is_active=True).first()

    if not request.user.is_superuser:
        if not target_role or target_role.id not in creatable_ids:
            messages.error(request, 'You are not permitted to assign this role.')
            return redirect(redirect_url)

    role_default_mods = [m for m in (target_role.allowed_modules if target_role else []) if m in valid_modules]
    if target_role and '*' in (target_role.allowed_modules or []):
        role_default_mods = [k for k, _ in MODULE_PERMISSION_CHOICES]

    final_custom_modules = (
        selected_custom_modules
        if sorted(selected_custom_modules) != sorted(role_default_mods)
        else []
    )

    name_parts = full_name.split(' ', 1)
    first_name = name_parts[0] if name_parts else ''
    last_name = name_parts[1] if len(name_parts) > 1 else ''
    dept_obj = Department.objects.filter(pk=int(dept_id_str)).first() if dept_id_str.isdigit() else None

    is_new_user = False
    saved_user = None
    linked_emp_obj = None

    with transaction.atomic():
        if profile_id.isdigit():
            profile = get_object_or_404(UserProfile.objects.select_related('user', 'role'), pk=int(profile_id))
            if not can_user_manage_target_profile(request.user, profile):
                messages.error(request, 'You do not have permission to edit this user.')
                return redirect(redirect_url)

            if User.objects.filter(username__iexact=username).exclude(pk=profile.user_id).exists():
                messages.error(request, f"Username '{username}' is already taken.")
                return redirect(redirect_url)

            u = profile.user
            u.username = username
            u.first_name = first_name
            u.last_name = last_name
            u.email = email
            if not u.is_superuser:
                u.is_active = is_active_checked and (not profile.is_archived)
            if password:
                u.set_password(password)
            u.save()

            profile.role = target_role
            profile.department = dept_obj
            profile.phone = phone
            if hasattr(profile, 'custom_modules'):
                profile.custom_modules = final_custom_modules
                profile.save(update_fields=['role', 'department', 'phone', 'custom_modules', 'updated_at'])
            else:
                profile.save()

            linked_emp_obj = _link_employee_to_user(employee_id_str, u, profile)
            _safe_log_audit(request, 'UPDATE', 'User', u.id, f"{u.username} ({target_role.name if target_role else 'No Role'})")
            messages.success(request, f"User '{u.username}' updated successfully.")
            saved_user = u
        else:
            if User.objects.filter(username__iexact=username).exists():
                messages.error(request, f"Username '{username}' already exists.")
                return redirect(redirect_url)
            if not password:
                messages.error(request, 'Password is required when creating a new user.')
                return redirect(redirect_url)

            u = User.objects.create_user(
                username=username,
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
                is_active=is_active_checked,
            )
            profile_kwargs = {
                'user': u,
                'role': target_role,
                'department': dept_obj,
                'phone': phone,
                'is_archived': False,
                'created_by': request.user,
            }
            if hasattr(UserProfile, 'custom_modules'):
                profile_kwargs['custom_modules'] = final_custom_modules

            profile = UserProfile.objects.create(**profile_kwargs)
            linked_emp_obj = _link_employee_to_user(employee_id_str, u, profile)
            _safe_log_audit(request, 'CREATE', 'User', u.id, f"{u.username} ({target_role.name if target_role else 'No Role'})")
            messages.success(request, f"User '{u.username}' created successfully.")
            is_new_user = True
            saved_user = u

    should_send = send_email_checked and password and saved_user and (saved_user.email or '').strip()
    if should_send:
        ok, err_detail = _send_user_credentials_email(
            request,
            saved_user,
            password,
            target_role,
            dept_obj=dept_obj,
            emp_obj=linked_emp_obj,
            custom_modules=final_custom_modules,
            is_new_user=is_new_user,
        )
        if ok:
            label = 'Login credentials' if is_new_user else 'Updated password'
            messages.info(request, f"{label} sent to {saved_user.email}.")
        else:
            messages.warning(
                request,
                f"User saved, but email could not be sent to {saved_user.email} ({err_detail}).",
            )
    elif send_email_checked and password and saved_user and not (saved_user.email or '').strip():
        messages.warning(request, "User saved, but no email address was entered to send credentials.")

    return redirect(redirect_url)


@erp_access_required()
@require_POST
def user_archive_toggle_view(request, pk):
    if not _can_access_user_role_page(request):
        messages.error(request, 'You do not have permission to archive or restore users.')
        return redirect('core:dashboard_placeholder')

    fallback_url = f"{reverse('core:user_role_management')}?tab=users"
    redirect_url = _resolve_safe_redirect_url(request.POST.get('next'), fallback_url)
    profile = get_object_or_404(UserProfile.objects.select_related('user', 'role'), pk=pk)

    if profile.user_id == request.user.id:
        messages.error(request, 'You cannot archive your own account.')
        return redirect(redirect_url)

    if not can_user_manage_target_profile(request.user, profile):
        messages.error(request, 'You do not have permission to archive or restore this user.')
        return redirect(redirect_url)

    with transaction.atomic():
        profile.is_archived = not profile.is_archived
        profile.save(update_fields=['is_archived', 'updated_at'])
        if not profile.user.is_superuser:
            profile.user.is_active = not profile.is_archived
            profile.user.save(update_fields=['is_active'])

    action_lbl = 'Archived' if profile.is_archived else 'Restored'
    _safe_log_audit(request, 'ARCHIVE' if profile.is_archived else 'RESTORE', 'User', profile.user_id, profile.user.username)
    messages.success(request, f"User '{profile.user.username}' {action_lbl.lower()}.")
    return redirect(redirect_url)


@erp_access_required()
@require_POST
def role_save_view(request):
    if not _can_access_user_role_page(request):
        messages.error(request, 'You do not have permission to manage roles.')
        return redirect('core:dashboard_placeholder')

    fallback_url = f"{reverse('core:user_role_management')}?tab=roles"
    redirect_url = _resolve_safe_redirect_url(request.POST.get('next'), fallback_url)

    role_id = request.POST.get('role_id', '').strip()
    name = request.POST.get('name', '').strip()
    description = request.POST.get('description', '').strip()

    if not name:
        messages.error(request, 'Role name is required.')
        return redirect(redirect_url)

    valid_modules = {k for k, _ in MODULE_PERMISSION_CHOICES}
    selected_modules = [m for m in request.POST.getlist('allowed_modules') if m in valid_modules]

    can_view = request.POST.get('can_view') == 'on' or True
    can_edit = request.POST.get('can_edit') == 'on'
    can_archive = request.POST.get('can_archive') == 'on'
    can_export = request.POST.get('can_export') == 'on'
    can_manage_users = request.POST.get('can_manage_users') == 'on'

    creatable_ids = [int(x) for x in request.POST.getlist('creatable_roles') if str(x).isdigit()]

    with transaction.atomic():
        if role_id.isdigit():
            role_obj = get_object_or_404(Role, pk=int(role_id))
            if Role.objects.filter(name__iexact=name).exclude(pk=role_obj.pk).exists():
                messages.error(request, f"Role '{name}' already exists.")
                return redirect(redirect_url)

            role_obj.name = name
            role_obj.description = description
            role_obj.allowed_modules = selected_modules
            role_obj.can_view = can_view
            role_obj.can_edit = can_edit
            role_obj.can_archive = can_archive
            role_obj.can_export = can_export
            role_obj.can_manage_users = can_manage_users
            role_obj.save()
            role_obj.creatable_roles.set(Role.objects.filter(pk__in=creatable_ids))

            _safe_log_audit(request, 'UPDATE', 'Role', role_obj.id, role_obj.name)
            messages.success(request, f"Role '{role_obj.name}' updated.")
        else:
            if Role.objects.filter(name__iexact=name).exists():
                messages.error(request, f"Role '{name}' already exists.")
                return redirect(redirect_url)

            code = _unique_role_code(name)
            role_obj = Role.objects.create(
                code=code,
                name=name,
                description=description,
                allowed_modules=selected_modules,
                can_view=can_view,
                can_edit=can_edit,
                can_archive=can_archive,
                can_export=can_export,
                can_manage_users=can_manage_users,
                is_system=False,
                is_active=True,
            )
            role_obj.creatable_roles.set(Role.objects.filter(pk__in=creatable_ids))

            _safe_log_audit(request, 'CREATE', 'Role', role_obj.id, role_obj.name)
            messages.success(request, f"Role '{role_obj.name}' created.")

    return redirect(redirect_url)


@erp_access_required()
@require_POST
def role_archive_toggle_view(request, pk):
    if not _can_access_user_role_page(request):
        messages.error(request, 'You do not have permission to archive or restore roles.')
        return redirect('core:dashboard_placeholder')

    fallback_url = f"{reverse('core:user_role_management')}?tab=roles"
    redirect_url = _resolve_safe_redirect_url(request.POST.get('next'), fallback_url)
    role_obj = get_object_or_404(Role, pk=pk)

    if role_obj.is_system and role_obj.is_active:
        messages.error(request, f"System role '{role_obj.name}' cannot be archived.")
        return redirect(redirect_url)

    role_obj.is_active = not role_obj.is_active
    role_obj.save(update_fields=['is_active', 'updated_at'])
    lbl = 'Restored' if role_obj.is_active else 'Archived'
    _safe_log_audit(request, 'RESTORE' if role_obj.is_active else 'ARCHIVE', 'Role', role_obj.id, role_obj.name)
    messages.success(request, f"Role '{role_obj.name}' {lbl.lower()}.")
    return redirect(redirect_url)