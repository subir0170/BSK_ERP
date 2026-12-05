from django.test import TestCase
from django.utils import timezone
from core.models import Company, GlobalSetting, AuditLog
from core.services import generate_reference_id, log_audit


class CoreServicesTest(TestCase):
    def test_standard_reference_id_generation(self):
        id1 = generate_reference_id('PRD', default_prefix='PRD', include_year=False, padding=5)
        id2 = generate_reference_id('PRD', default_prefix='PRD', include_year=False, padding=5)
        self.assertEqual(id1, 'PRD-00001')
        self.assertEqual(id2, 'PRD-00002')
        self.assertNotIn('BSK', id1)

    def test_warehouse_short_padding_id(self):
        wh_id = generate_reference_id('WH', default_prefix='WH', include_year=False, padding=3)
        self.assertEqual(wh_id, 'WH-001')

    def test_year_based_reference_id_generation(self):
        current_year = timezone.now().year
        so1 = generate_reference_id('SO', default_prefix='SO', include_year=True, padding=5)
        so2 = generate_reference_id('SO', default_prefix='SO', include_year=True, padding=5)
        self.assertEqual(so1, f'SO-{current_year}-00001')
        self.assertEqual(so2, f'SO-{current_year}-00002')

    def test_audit_log_creation(self):
        company = Company.objects.create(name="Test Bag Factory")
        log = log_audit(
            user=None,
            action="CREATE",
            model_name="Company",
            object_id=company.id,
            object_repr=str(company),
            changes={"name": "Test Bag Factory"}
        )
        self.assertEqual(AuditLog.objects.count(), 1)
        self.assertEqual(log.action, "CREATE")