from decimal import Decimal
from django.core.management.base import BaseCommand
from inventory.models import Category, Unit, UnitConversion, Warehouse, InternalLocation


PRODUCT_CATEGORIES = [
    ("Backpack", "Everyday and outdoor backpacks"),
    ("School Bag", "Kids and student school bags"),
    ("Laptop Bag", "Padded laptop backpacks and sleeves"),
    ("Travel Bag", "Duffel, luggage, and travel bags"),
    ("Office Bag", "Executive briefcase and messenger bags"),
]

RAW_MATERIAL_CATEGORIES = [
    ("Fabric", "Polyester, Nylon, Canvas, Oxford, Jute fabrics"),
    ("Zipper & Runner", "Nylon coil, metal, waterproof zippers and sliders"),
    ("Thread", "High-tenacity polyester and nylon sewing threads"),
    ("Buckle & Accessories", "Side-release buckles, D-rings, hooks, webbing"),
    ("Foam & Lining", "EVA foam, EPE foam, PE board, inner lining fabric"),
    ("Label & Packaging", "Woven labels, rubber logos, hangtags, polybags, cartons"),
]

UNITS = [
    ("Piece", "pcs"),
    ("Meter", "m"),
    ("Yard", "yd"),
    ("Kilogram", "kg"),
    ("Gram", "g"),
    ("Roll", "roll"),
    ("Dozen", "dz"),
    ("Cone", "cone"),
]


class Command(BaseCommand):
    help = "Seeds default bag manufacturing categories, units, conversions, and main warehouse."

    def handle(self, *args, **options):
        cat_count = 0
        for name, desc in PRODUCT_CATEGORIES:
            _, created = Category.objects.get_or_create(
                name=name,
                category_type='PRODUCT',
                defaults={'description': desc}
            )
            if created:
                cat_count += 1

        for name, desc in RAW_MATERIAL_CATEGORIES:
            _, created = Category.objects.get_or_create(
                name=name,
                category_type='RAW_MATERIAL',
                defaults={'description': desc}
            )
            if created:
                cat_count += 1

        unit_objs = {}
        unit_count = 0
        for name, code in UNITS:
            obj, created = Unit.objects.get_or_create(
                short_code=code,
                defaults={'name': name}
            )
            unit_objs[code] = obj
            if created:
                unit_count += 1

        # Default Unit Conversions
        conversions = [
            ('yd', 'm', Decimal('0.914400')),
            ('m', 'yd', Decimal('1.093613')),
            ('dz', 'pcs', Decimal('12.000000')),
            ('kg', 'g', Decimal('1000.000000')),
        ]
        for from_code, to_code, factor in conversions:
            if from_code in unit_objs and to_code in unit_objs:
                UnitConversion.objects.get_or_create(
                    from_unit=unit_objs[from_code],
                    to_unit=unit_objs[to_code],
                    defaults={'factor': factor}
                )

        # Default Warehouse and Internal Locations
        wh, _ = Warehouse.objects.get_or_create(
            name="Main Factory Warehouse",
            defaults={'address': 'Factory Ground Floor Central Store'}
        )

        locations = [
            ("FAB-01", "Fabric Storage Zone", "Main rack for rolls of polyester, nylon, and canvas"),
            ("ACC-01", "Zipper & Accessories Store", "Bin shelves for zippers, runners, threads, and buckles"),
            ("FG-01", "Finished Goods Store", "QC-passed packed bags ready for export shipment"),
        ]
        for code, name, desc in locations:
            InternalLocation.objects.get_or_create(
                warehouse=wh,
                code=code,
                defaults={'name': name, 'description': desc}
            )

        self.stdout.write(self.style.SUCCESS(
            f"Done! Added {cat_count} categories, {unit_count} units, and configured {wh.reference_id} ({wh.name})."
        ))