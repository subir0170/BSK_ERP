from datetime import date
from decimal import Decimal
from django.test import TestCase
from core.models import Country, Currency
from inventory.models import Category, Unit, Warehouse, InternalLocation, Product
from sales.models import Customer, BagDesign, SampleRequest
from sales.services import (
    create_design_version, create_multi_design_sales_order,
    confirm_sales_order, approve_sample_request, can_start_mass_production
)


class SalesAndDesignWorkflowTest(TestCase):
    def setUp(self):
        self.country = Country.objects.create(name="Bangladesh", code="BD", phone_code="+880")
        self.currency = Currency.objects.create(name="Bangladeshi Taka", code="BDT", symbol="৳")
        self.customer = Customer.objects.create(name="ABC International", country=self.country, currency=self.currency)

        cat = Category.objects.create(name="School Bag", category_type="PRODUCT")
        unit = Unit.objects.create(name="Piece", short_code="pcs")
        wh = Warehouse.objects.create(name="Main Warehouse")
        loc = InternalLocation.objects.create(warehouse=wh, name="FG Store", code="FG-01")

        self.prod_school = Product.objects.create(name="School Bag", category=cat, internal_location=loc, unit=unit)
        self.prod_laptop = Product.objects.create(name="Laptop Bag", category=cat, internal_location=loc, unit=unit)

        self.design_a = BagDesign.objects.create(name="School Bag Design A", product=self.prod_school)
        self.ver_a1 = create_design_version(
            design=self.design_a,
            spec_data={'fabric_type': '600D Polyester', 'dimensions': '42x30x15cm'}
        )
        self.design_b = BagDesign.objects.create(name="School Bag Design B", product=self.prod_school)
        self.ver_b1 = create_design_version(
            design=self.design_b,
            spec_data={'fabric_type': '900D Oxford', 'dimensions': '44x32x16cm'}
        )

    def test_multi_design_sales_order_and_snapshot_immutability(self):
        order = create_multi_design_sales_order(
            customer=self.customer,
            order_data={'order_date': date.today(), 'currency': self.currency},
            lines_data=[
                {
                    'product': self.prod_school,
                    'bag_design': self.design_a,
                    'design_version': self.ver_a1,
                    'quantity': Decimal('2000'),
                    'unit_price': Decimal('500.00'),
                    'require_sample_approval': True,
                },
                {
                    'product': self.prod_school,
                    'bag_design': self.design_b,
                    'design_version': self.ver_b1,
                    'quantity': Decimal('1000'),
                    'unit_price': Decimal('650.00'),
                    'require_sample_approval': False,
                },
            ]
        )
        confirm_sales_order(sales_order=order)
        self.assertEqual(order.lines.count(), 2)
        self.assertEqual(order.grand_total, Decimal('1650000.00'))

        # Now create V02 of Design A with different fabric
        ver_a2 = create_design_version(
            design=self.design_a,
            spec_data={'fabric_type': '1680D Ballistic Nylon'},
            change_note='Upgraded fabric'
        )
        self.assertEqual(ver_a2.version_code, f"{self.design_a.reference_id}-V02")

        # Confirmed order line MUST still keep V01 snapshot
        line1 = order.lines.get(bag_design=self.design_a)
        self.assertEqual(line1.specification_snapshot['fabric_type'], '600D Polyester')

    def test_sample_approval_blocks_production_until_approved(self):
        order = create_multi_design_sales_order(
            customer=self.customer,
            order_data={'order_date': date.today(), 'currency': self.currency},
            lines_data=[{
                'product': self.prod_school,
                'bag_design': self.design_a,
                'design_version': self.ver_a1,
                'quantity': Decimal('500'),
                'unit_price': Decimal('400.00'),
                'require_sample_approval': True,
            }]
        )
        confirm_sales_order(sales_order=order)
        line = order.lines.first()

        # Before sample approval -> Blocked
        allowed, _ = can_start_mass_production(line)
        self.assertFalse(allowed)

        # Create & approve sample
        smp = SampleRequest.objects.create(
            sales_order=order,
            sales_order_line=line,
            bag_design=self.design_a,
            design_version=self.ver_a1,
            sample_date=date.today(),
        )
        approve_sample_request(sample_request=smp, approval_status='APPROVED', approval_note='Client approved')
        line.refresh_from_db()

        # After sample approval -> Allowed
        allowed_after, _ = can_start_mass_production(line)
        self.assertTrue(allowed_after)