from datetime import date
from decimal import Decimal
from django.test import TestCase
from core.models import Country, Currency
from inventory.models import Category, Unit, Warehouse, InternalLocation, Product, Stock
from inventory.services import post_stock_movement
from sales.models import Customer, BagDesign
from sales.services import create_design_version, create_multi_design_sales_order
from import_shipment.models import ShipmentDispatch
from import_shipment.services import create_commercial_invoice_from_order, confirm_shipment_dispatch


class ExportInvoiceAndShipmentStockTest(TestCase):
    def setUp(self):
        country = Country.objects.create(name="Germany", code="DE", phone_code="+49")
        self.currency = Currency.objects.create(name="US Dollar", code="USD", symbol="$")
        self.customer = Customer.objects.create(name="Berlin Gear GmbH", country=country, currency=self.currency)

        cat = Category.objects.create(name="Backpacks", category_type="PRODUCT")
        unit = Unit.objects.create(name="Pieces", short_code="pcs")
        wh = Warehouse.objects.create(name="Export FG Store")
        self.fg_loc = InternalLocation.objects.create(warehouse=wh, name="Export Bay 1", code="FG-01")

        self.bag = Product.objects.create(name="Urban Commuter Bag", category=cat, internal_location=self.fg_loc, unit=unit)
        post_stock_movement(
            movement_type='IN', item_type='PRODUCT', product=self.bag,
            internal_location=self.fg_loc, quantity=Decimal('300.000'), reference_id='PROD-OUT'
        )

        design = BagDesign.objects.create(name="Urban Bag Design", product=self.bag)
        ver = create_design_version(design=design, spec_data={'dimensions': '42x28x15cm'})

        self.so = create_multi_design_sales_order(
            customer=self.customer,
            order_data={'order_date': date.today(), 'currency': self.currency},
            lines_data=[{
                'product': self.bag, 'bag_design': design, 'design_version': ver,
                'quantity': Decimal('200.00'), 'unit_price': Decimal('15.00'), 'require_sample_approval': False
            }]
        )

    def test_commercial_invoice_and_shipment_deducts_finished_stock(self):
        inv = create_commercial_invoice_from_order(
            sales_order=self.so,
            invoice_data={'invoice_date': date.today(), 'incoterms': 'FOB', 'lc_contract_no': 'LC-9988'}
        )
        self.assertEqual(inv.grand_total, Decimal('3000.00'))

        shp = ShipmentDispatch.objects.create(
            invoice=inv, sales_order=self.so, source_location=self.fg_loc,
            dispatch_date=date.today(), bl_awb_number='MAEU-778899'
        )
        confirm_shipment_dispatch(shipment=shp)

        fg_stock = Stock.objects.get(product=self.bag, internal_location=self.fg_loc)
        self.assertEqual(fg_stock.quantity, Decimal('100.000'))  # 300 - 200 = 100