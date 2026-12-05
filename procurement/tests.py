from datetime import date
from decimal import Decimal
from django.test import TestCase
from core.models import Country, Currency
from inventory.models import Category, Unit, Warehouse, InternalLocation, RawMaterial, Stock
from procurement.models import Supplier, GoodsReceiptNote, GoodsReceiptLine
from procurement.services import create_purchase_order, confirm_goods_receipt


class ProcurementToInventoryStockTest(TestCase):
    def setUp(self):
        self.country = Country.objects.create(name="Bangladesh", code="BD", phone_code="+880")
        self.currency = Currency.objects.create(name="Bangladeshi Taka", code="BDT", symbol="৳")
        self.supplier = Supplier.objects.create(
            name="Padma Weaving & Fabrics Ltd.",
            supplier_type="LOCAL",
            country=self.country,
            currency=self.currency,
            payment_terms="Net 30 Days",
        )

        cat = Category.objects.create(name="Fabric", category_type="RAW_MATERIAL")
        unit = Unit.objects.create(name="Yard", short_code="yds")
        wh = Warehouse.objects.create(name="Main Raw Store")
        self.loc = InternalLocation.objects.create(warehouse=wh, name="Rack A1", code="RM-01")

        self.fabric = RawMaterial.objects.create(
            name="1680D Ballistic Nylon",
            category=cat,
            internal_location=self.loc,
            unit=unit,
            unit_cost=Decimal("300.00"),
        )

    def test_po_and_grn_automatically_increases_inventory_stock(self):
        po = create_purchase_order(
            supplier=self.supplier,
            order_data={'order_date': date.today(), 'currency': self.currency},
            lines_data=[{
                'raw_material': self.fabric,
                'ordered_quantity': Decimal('500.000'),
                'unit_price': Decimal('300.00'),
            }]
        )
        po.status = 'ISSUED'
        po.save(update_fields=['status'])

        # Receive 300 yds first (Partial)
        grn1 = GoodsReceiptNote.objects.create(
            purchase_order=po,
            receipt_date=date.today(),
            challan_number="CH-101",
        )
        GoodsReceiptLine.objects.create(
            grn=grn1,
            po_line=po.lines.first(),
            raw_material=self.fabric,
            destination_location=self.loc,
            received_quantity=Decimal('300.000'),
        )
        confirm_goods_receipt(grn=grn1)

        po.refresh_from_db()
        self.assertEqual(po.status, 'PARTIALLY_RECEIVED')

        stock = Stock.objects.get(raw_material=self.fabric, internal_location=self.loc)
        self.assertEqual(stock.quantity, Decimal('300.000'))