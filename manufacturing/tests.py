from datetime import date
from decimal import Decimal
from django.test import TestCase
from inventory.models import Category, Unit, Warehouse, InternalLocation, Product, RawMaterial, Stock
from inventory.services import post_stock_movement
from sales.models import BagDesign
from sales.services import create_design_version
from manufacturing.models import BillOfMaterials, BOMLine, ProductionOrder
from manufacturing.services import issue_materials_for_work_order, record_production_output


class ManufacturingBOMToFinishedGoodsTest(TestCase):
    def setUp(self):
        p_cat = Category.objects.create(name="Backpacks", category_type="PRODUCT")
        r_cat = Category.objects.create(name="Fabrics", category_type="RAW_MATERIAL")
        pcs = Unit.objects.create(name="Pieces", short_code="pcs")
        yds = Unit.objects.create(name="Yards", short_code="yds")

        wh = Warehouse.objects.create(name="Main Factory Store")
        self.rm_loc = InternalLocation.objects.create(warehouse=wh, name="Fabric Rack", code="RM-01")
        self.fg_loc = InternalLocation.objects.create(warehouse=wh, name="Finished Goods", code="FG-01")

        self.bag_product = Product.objects.create(
            name="Pro Travel Backpack", category=p_cat, internal_location=self.fg_loc, unit=pcs
        )
        self.fabric = RawMaterial.objects.create(
            name="1680D Nylon", category=r_cat, internal_location=self.rm_loc, unit=yds, unit_cost=Decimal("300.00")
        )

        # Add 500 yds opening fabric stock
        post_stock_movement(
            movement_type='IN', item_type='RAW_MATERIAL', raw_material=self.fabric,
            internal_location=self.rm_loc, quantity=Decimal('500.000'), reference_id='OPENING'
        )

        design = BagDesign.objects.create(name="Pro Backpack Design", product=self.bag_product)
        self.version = create_design_version(design=design, spec_data={'dimensions': '45x30x18cm'})

        self.bom = BillOfMaterials.objects.create(
            name="Standard Pro Backpack BOM", product=self.bag_product, design_version=self.version
        )
        # 1.50 yds per bag + 0% wastage = 150 yds for 100 bags
        BOMLine.objects.create(
            bom=self.bom, section='BODY_FABRIC', raw_material=self.fabric,
            quantity_per_unit=Decimal('1.5000'), wastage_percent=Decimal('0.00')
        )

    def test_work_order_consumes_raw_material_and_adds_finished_bags(self):
        wo = ProductionOrder.objects.create(
            bom=self.bom, product=self.bag_product, design_version=self.version,
            target_quantity=Decimal('100.00'), start_date=date.today(), destination_location=self.fg_loc
        )
        issue_materials_for_work_order(production_order=wo)

        rm_stock = Stock.objects.get(raw_material=self.fabric, internal_location=self.rm_loc)
        self.assertEqual(rm_stock.quantity, Decimal('350.000'))  # 500 - 150 = 350

        record_production_output(production_order=wo, good_qty=Decimal('100.00'))
        wo.refresh_from_db()
        self.assertEqual(wo.status, 'COMPLETED')

        fg_stock = Stock.objects.get(product=self.bag_product, internal_location=self.fg_loc)
        self.assertEqual(fg_stock.quantity, Decimal('100.000'))