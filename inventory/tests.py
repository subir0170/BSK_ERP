from decimal import Decimal
from django.test import TestCase
from django.core.exceptions import ValidationError
from inventory.models import Category, Unit, Warehouse, InternalLocation, Product, RawMaterial, Stock
from inventory.services import post_stock_movement, execute_stock_transfer


class InventoryCoreTest(TestCase):
    def setUp(self):
        self.cat_prod = Category.objects.create(name="School Bag", category_type="PRODUCT")
        self.cat_raw = Category.objects.create(name="Fabric", category_type="RAW_MATERIAL")
        self.unit_pcs = Unit.objects.create(name="Piece", short_code="pcs")
        self.unit_mtr = Unit.objects.create(name="Meter", short_code="m")
        self.wh = Warehouse.objects.create(name="Main Factory Warehouse")
        self.loc1 = InternalLocation.objects.create(warehouse=self.wh, name="Fabric Rack A", code="FAB-A1")
        self.loc2 = InternalLocation.objects.create(warehouse=self.wh, name="Cutting Floor", code="CUT-01")

    def test_auto_reference_ids(self):
        self.assertEqual(self.wh.reference_id, "WH-001")
        prod = Product.objects.create(
            name="Classic School Bag",
            category=self.cat_prod,
            internal_location=self.loc1,
            unit=self.unit_pcs,
        )
        raw = RawMaterial.objects.create(
            name="600D Polyester Fabric",
            category=self.cat_raw,
            internal_location=self.loc1,
            unit=self.unit_mtr,
        )
        self.assertEqual(prod.reference_id, "PRD-00001")
        self.assertEqual(raw.reference_id, "RAW-00001")

    def test_stock_posting_and_duplicate_prevention(self):
        raw = RawMaterial.objects.create(
            name="Nylon Zipper #5",
            category=self.cat_raw,
            internal_location=self.loc1,
            unit=self.unit_pcs,
        )
        post_stock_movement(
            movement_type='IN',
            item_type='RAW_MATERIAL',
            raw_material=raw,
            internal_location=self.loc1,
            quantity=Decimal('500.000'),
            reference_type='GRN',
            reference_id='GRN-00001',
            posting_key='GRN_LINE_1',
        )
        stock = Stock.objects.get(raw_material=raw, internal_location=self.loc1)
        self.assertEqual(stock.quantity, Decimal('500.000'))

        # Duplicate posting must fail
        with self.assertRaises(ValidationError):
            post_stock_movement(
                movement_type='IN',
                item_type='RAW_MATERIAL',
                raw_material=raw,
                internal_location=self.loc1,
                quantity=Decimal('500.000'),
                reference_type='GRN',
                reference_id='GRN-00001',
                posting_key='GRN_LINE_1',
            )

    def test_stock_transfer_between_locations(self):
        raw = RawMaterial.objects.create(
            name="Foam Sheet 5mm",
            category=self.cat_raw,
            internal_location=self.loc1,
            unit=self.unit_mtr,
        )
        post_stock_movement(
            movement_type='IN',
            item_type='RAW_MATERIAL',
            raw_material=raw,
            internal_location=self.loc1,
            quantity=Decimal('100.000'),
            reference_type='OPENING',
            reference_id='OP-01',
        )
        execute_stock_transfer(
            item_type='RAW_MATERIAL',
            raw_material=raw,
            from_location=self.loc1,
            to_location=self.loc2,
            quantity=Decimal('40.000'),
        )
        s1 = Stock.objects.get(raw_material=raw, internal_location=self.loc1)
        s2 = Stock.objects.get(raw_material=raw, internal_location=self.loc2)
        self.assertEqual(s1.quantity, Decimal('60.000'))
        self.assertEqual(s2.quantity, Decimal('40.000'))