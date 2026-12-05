from functools import wraps
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect

from .models import MODULE_PERMISSION_CHOICES, Role, UserProfile


def is_super_admin_user(user):
    """Return True only if user is Super Admin (Django superuser or super_admin role)."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'is_superuser', False):
        return True
    profile = UserProfile.objects.select_related('role').filter(user=user, is_archived=False).first()
    return bool(profile and profile.role and profile.role.is_active and profile.role.code == 'super_admin')


def get_or_create_user_profile(user):
    """Return UserProfile for a user, ensuring default roles exist."""
    if not user or not getattr(user, 'is_authenticated', False):
        return None

    Role.ensure_defaults()
    profile = UserProfile.objects.select_related('role', 'department').filter(user=user).first()
    if not profile:
        default_code = 'super_admin' if user.is_superuser else 'employee'
        default_role = Role.objects.filter(code=default_code).first()
        profile = UserProfile.objects.create(
            user=user,
            role=default_role,
            is_archived=False,
        )
    elif not profile.role and user.is_superuser:
        profile.role = Role.objects.filter(code='super_admin').first()
        profile.save(update_fields=['role'])

    return profile


def get_user_allowed_apps(user):
    """Return set of allowed app slugs for a user (custom_modules override if set, else Role modules)."""
    if not user or not getattr(user, 'is_authenticated', False):
        return set()
    if user.is_superuser:
        return {'*'}

    profile = get_or_create_user_profile(user)
    if not profile or profile.is_archived or not getattr(user, 'is_active', True):
        return set()

    if profile.role and profile.role.is_active and profile.role.code in ('super_admin', 'admin'):
        return {'*'}

    valid_codes = {k for k, _ in MODULE_PERMISSION_CHOICES}
    custom_mods = getattr(profile, 'custom_modules', None) or []
    if isinstance(custom_mods, list) and len(custom_mods) > 0:
        filtered_custom = {m for m in custom_mods if m in valid_codes or m == '*'}
        if '*' in filtered_custom:
            return {'*'}
        return filtered_custom

    if not profile.role or not profile.role.is_active:
        return set()

    mods = {m for m in (profile.role.allowed_modules or []) if m in valid_codes or m == '*'}
    if '*' in mods:
        return {'*'}
    return mods


def has_module_permission(user, app_slug):
    """Return True if user has access to the requested ERP app/module."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if user.is_superuser:
        return True
    if not app_slug:
        return True

    allowed = get_user_allowed_apps(user)
    return '*' in allowed or app_slug in allowed


def get_creatable_roles_queryset(user):
    """Return queryset of Role objects this user is allowed to assign when creating/managing users."""
    Role.ensure_defaults()
    active_roles = Role.objects.filter(is_active=True).order_by('name')

    if not user or not getattr(user, 'is_authenticated', False):
        return Role.objects.none()
    if user.is_superuser:
        return active_roles

    profile = get_or_create_user_profile(user)
    if not profile or profile.is_archived or not profile.role or not profile.role.is_active:
        return Role.objects.none()
    if profile.role.code in ('super_admin', 'admin'):
        return active_roles
    if not profile.role.can_manage_users:
        return Role.objects.none()

    return profile.role.creatable_roles.filter(is_active=True).order_by('name')


def can_user_manage_target_profile(actor_user, target_profile):
    """Check whether actor_user can edit/archive/restore target_profile."""
    if not actor_user or not getattr(actor_user, 'is_authenticated', False) or not target_profile:
        return False
    if actor_user.is_superuser:
        return True

    actor_profile = get_or_create_user_profile(actor_user)
    if not actor_profile or actor_profile.is_archived or not actor_profile.role or not actor_profile.role.is_active:
        return False
    if not actor_profile.role.can_manage_users:
        return False
    if actor_profile.role.code == 'super_admin':
        return True

    if target_profile.user.is_superuser:
        return False
    if target_profile.role and target_profile.role.code == 'super_admin':
        return False

    if actor_profile.role.code == 'admin':
        return True

    allowed_ids = set(actor_profile.role.creatable_roles.values_list('id', flat=True))
    return bool(target_profile.role_id and target_profile.role_id in allowed_ids)


def _matches_explicit_roles(user, profile, roles):
    """Optional explicit role check if @erp_access_required('hr_manager', ...) is passed."""
    if not roles:
        return True
    if user.is_superuser:
        return True
    if not profile or not profile.role or not profile.role.is_active:
        return False

    wanted = {str(r).strip().lower() for r in roles if str(r).strip()}
    if not wanted:
        return True

    role_code = (profile.role.code or '').strip().lower()
    role_name = (profile.role.name or '').strip().lower()
    return role_code in wanted or role_name in wanted


def _safe_fallback_redirect(request, allowed_apps):
    """Pick a safe destination without looping back to the blocked path."""
    current_path = request.path or ''
    candidates = []
    if 'hrm' in allowed_apps:
        candidates.append('hrm:dashboard')
    if 'accounting' in allowed_apps:
        candidates.append('accounting:dashboard')
    candidates.append('core:dashboard_placeholder')

    from django.urls import reverse, NoReverseMatch
    for url_name in candidates:
        try:
            target_url = reverse(url_name)
            if target_url != current_path:
                return redirect(url_name)
        except NoReverseMatch:
            continue
    return redirect('core:login')


def erp_access_required(*roles, module=None, require_edit=False):
    """
    Central ERP permission decorator.
    - Checks login, active status & archive status
    - Automatically detects current app_name if module is omitted
    - Checks allowed modules (custom_modules or Role.allowed_modules) and optional roles
    - Checks can_edit on write/POST requests when configured
    """
    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            user = request.user
            if user.is_superuser:
                return view_func(request, *args, **kwargs)

            profile = get_or_create_user_profile(user)
            if not profile or profile.is_archived or not getattr(user, 'is_active', True):
                logout(request)
                messages.error(request, 'Your ERP account is archived or inactive. Contact administrator.')
                return redirect('core:login')

            if not _matches_explicit_roles(user, profile, roles):
                messages.error(request, 'Your role does not have permission for this action.')
                return _safe_fallback_redirect(request, get_user_allowed_apps(user))

            target_module = module
            if not target_module and getattr(request, 'resolver_match', None):
                target_module = request.resolver_match.app_name

            if target_module and not has_module_permission(user, target_module):
                messages.error(request, 'You do not have permission to access this module.')
                return _safe_fallback_redirect(request, get_user_allowed_apps(user))

            if (require_edit or request.method == 'POST') and profile.role and not profile.role.can_edit:
                path_low = (request.path or '').lower()
                write_keywords = (
                    'save', 'create', 'edit', 'archive', 'restore',
                    'delete', 'import', 'generate', 'approve', 'reject', 'lock', 'pay'
                )
                if any(k in path_low for k in write_keywords):
                    messages.error(request, 'Your current role has View-Only permission.')
                    referer = request.META.get('HTTP_REFERER')
                    if referer and referer != request.build_absolute_uri():
                        return redirect(referer)
                    return _safe_fallback_redirect(request, get_user_allowed_apps(user))

            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator