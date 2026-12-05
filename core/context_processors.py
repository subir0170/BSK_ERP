from .models import BillingNotice, Company
from .permissions import (
    get_creatable_roles_queryset,
    get_or_create_user_profile,
    get_user_allowed_apps,
    is_super_admin_user,
)


def erp_permissions_context(request):
    try:
        erp_company = Company.objects.first()
    except Exception:
        erp_company = None

    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {
            'erp_company': erp_company,
            'allowed_apps': set(),
            'can_edit_erp': False,
            'can_archive_erp': False,
            'can_export_erp': False,
            'can_manage_users_erp': False,
            'creatable_role_ids': [],
            'current_erp_role_name': '',
            'is_super_admin_erp': False,
            'is_admin_erp': False,
            'pending_billing_notice': None,
        }

    if user.is_superuser:
        return {
            'erp_company': erp_company,
            'allowed_apps': {'*'},
            'can_edit_erp': True,
            'can_archive_erp': True,
            'can_export_erp': True,
            'can_manage_users_erp': True,
            'creatable_role_ids': [],
            'current_erp_role_name': 'Super Admin',
            'is_super_admin_erp': True,
            'is_admin_erp': False,
            'pending_billing_notice': None,
        }

    profile = get_or_create_user_profile(user)
    role = profile.role if (profile and not profile.is_archived) else None
    allowed = get_user_allowed_apps(user)
    creatable_ids = list(get_creatable_roles_queryset(user).values_list('id', flat=True))

    is_sa = is_super_admin_user(user)
    is_adm = bool(role and role.is_active and role.code == 'admin')

    pending_notice = None
    if is_adm and not is_sa:
        try:
            pending_notice = (
                BillingNotice.objects.filter(is_active=True, is_acknowledged=False)
                .order_by('-created_at')
                .first()
            )
        except Exception:
            pending_notice = None

    return {
        'erp_company': erp_company,
        'allowed_apps': allowed,
        'can_edit_erp': bool(role and role.is_active and role.can_edit),
        'can_archive_erp': bool(role and role.is_active and role.can_archive),
        'can_export_erp': bool(role and role.is_active and role.can_export),
        'can_manage_users_erp': bool(role and role.is_active and role.can_manage_users),
        'creatable_role_ids': creatable_ids,
        'current_erp_role_name': role.name if role else 'Unassigned',
        'is_super_admin_erp': is_sa,
        'is_admin_erp': is_adm,
        'pending_billing_notice': pending_notice,
    }