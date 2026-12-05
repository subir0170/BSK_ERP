import json
import logging
from django.db import IntegrityError, transaction
from django.utils import timezone
from .models import IDSequence, AuditLog

logger = logging.getLogger(__name__)


def _sanitize_changes(changes):
    """Ensure changes dict is JSON-serializable for AuditLog.changes JSONField."""
    if not changes:
        return {}
    if isinstance(changes, dict):
        try:
            json.dumps(changes)
            return changes
        except (TypeError, ValueError):
            return {str(k): str(v) for k, v in changes.items()}
    return {'value': str(changes)}


def generate_reference_id(sequence_code, default_prefix=None, include_year=False, padding=5):
    """
    Concurrency-safe Automatic Reference ID Generator.
    Examples:
    - PRD-00001 (include_year=False, padding=5)
    - WH-001 (include_year=False, padding=3)
    - SO-2026-00001 (include_year=True, padding=5)
    """
    code_norm = (sequence_code or 'SEQ').strip().upper()[:30] or 'SEQ'
    prefix_to_use = ((default_prefix or code_norm).strip().upper()[:20]) or code_norm
    safe_padding = max(1, min(int(padding or 5), 15))
    current_year = timezone.now().year

    with transaction.atomic():
        try:
            sequence, _ = IDSequence.objects.select_for_update().get_or_create(
                code=code_norm,
                defaults={
                    'prefix': prefix_to_use,
                    'include_year': bool(include_year),
                    'padding': safe_padding,
                    'last_number': 0,
                    'last_year': current_year if include_year else None,
                },
            )
        except IntegrityError:
            sequence = IDSequence.objects.select_for_update().get(code=code_norm)

        if sequence.include_year:
            if sequence.last_year != current_year:
                sequence.last_year = current_year
                sequence.last_number = 0

        sequence.last_number += 1
        sequence.save(update_fields=['last_number', 'last_year', 'updated_at'])

        pad_len = max(1, int(sequence.padding or safe_padding))
        number_str = str(sequence.last_number).zfill(pad_len)

        if sequence.include_year:
            return f"{sequence.prefix}-{current_year}-{number_str}"
        return f"{sequence.prefix}-{number_str}"


def log_audit(user, action, model_name, object_id, object_repr='', changes=None, ip_address=None):
    """
    Records an audit trail entry for critical ERP actions safely.
    """
    actor = None
    if user is not None and getattr(user, 'is_authenticated', False) and getattr(user, 'pk', None):
        actor = user

    try:
        return AuditLog.objects.create(
            user=actor,
            action=str(action or 'ACTION')[:50],
            model_name=str(model_name or '')[:100],
            object_id=str(object_id or '')[:100],
            object_repr=str(object_repr or '')[:255],
            changes=_sanitize_changes(changes),
            ip_address=ip_address,
        )
    except Exception as exc:
        logger.warning("Failed to write AuditLog entry: %s", exc)
        return None