from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.mail.backends.smtp import EmailBackend
from .models import SystemMailSettings


def is_super_admin(user):
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'is_superuser', False):
        return True
    try:
        from .models import UserProfile
        profile = UserProfile.objects.select_related('role').filter(user=user, is_archived=False).first()
        return bool(profile and profile.role and profile.role.is_active and profile.role.code == 'super_admin')
    except Exception:
        return False


def get_smtp_backend_and_sender():
    """
    Resolve SMTP connection and sender address using Super Admin's saved settings first,
    falling back to Django's configured SMTP settings when not configured in DB.
    """
    mail_cfg = SystemMailSettings.objects.filter(is_active=True).order_by('id').first()
    if mail_cfg:
        sender = (mail_cfg.sender_email or '').strip()
        app_pass = mail_cfg.get_app_password()
        if sender and app_pass:
            host = (mail_cfg.host or 'smtp.gmail.com').strip()
            port = int(mail_cfg.port or 587)
            use_ssl = bool(mail_cfg.use_ssl)
            use_tls = False if use_ssl else bool(mail_cfg.use_tls)

            conn = EmailBackend(
                host=host,
                port=port,
                username=sender,
                password=app_pass,
                use_tls=use_tls,
                use_ssl=use_ssl,
                fail_silently=False,
                timeout=15,
            )
            display_name = (mail_cfg.from_display_name or getattr(settings, 'ERP_BRAND_NAME', '') or 'System').strip()
            from_email = f"{display_name} <{sender}>" if display_name else sender
            return conn, from_email

    from_email = (
        getattr(settings, 'DEFAULT_FROM_EMAIL', None)
        or getattr(settings, 'EMAIL_HOST_USER', None)
        or 'noreply@example.com'
    )
    return get_connection(fail_silently=False), from_email


def send_erp_html_email(subject, text_body, html_body, recipient_list):
    """Send plain-text + HTML email via Super Admin's SMTP settings or Django SMTP."""
    recipients = [r.strip() for r in (recipient_list or []) if (r or '').strip()]
    if not recipients:
        return 0

    conn, from_email = get_smtp_backend_and_sender()
    msg = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=from_email,
        to=recipients,
        connection=conn,
    )
    if html_body:
        msg.attach_alternative(html_body, 'text/html')
    return msg.send(fail_silently=False)