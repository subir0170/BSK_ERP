import os
from decimal import Decimal, InvalidOperation
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from core.permissions import erp_access_required
from core.services import log_audit
from core.excel_utils import export_queryset_to_excel_csv, parse_uploaded_excel_csv
from .models import (
    Category, Unit, UnitConversion, Warehouse, InternalLocation,
    Product, RawMaterial, Stock, StockMovement, StockTransfer
)
from .services import post_stock_movement, execute_stock_transfer

ALLOWED_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}
MAX_IMAGE_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB


def validate_uploaded_image(img_file):
    if not img_file:
        return None
    ext = os.path.splitext(img_file.name)[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return "Invalid image format. Allowed: JPG, JPEG, PNG, WEBP."
    if img_file.size > MAX_IMAGE_SIZE_BYTES:
        return "Image file size must be under 5 MB."
    return None


@erp_access_required()
def dashboard_view(request):
    total_products = Product.objects.filter(is_active=True).count()
    total_raw_materials = RawMaterial.objects.filter(is_active=True).count()
    total_warehouses = Warehouse.objects.filter(is_active=True).count()
    total_locations = InternalLocation.objects.filter(is_active=True).count()

    stock_totals = Stock.objects.aggregate(
        total_on_hand=Sum('quantity'),
        total_reserved=Sum('reserved_quantity')
    )
    total_on_hand = stock_totals['total_on_hand'] or Decimal('0.000')
    total_reserved = stock_totals['total_reserved'] or Decimal('0.000')

    warehouse_hubs = []
    for wh in Warehouse.objects.filter(is_active=True).order_by('reference_id'):
        agg = Stock.objects.filter(warehouse=wh).aggregate(
            on_hand=Sum('quantity'),
            reserved=Sum('reserved_quantity')
        )
        oh = agg['on_hand'] or Decimal('0.000')
        res = agg['reserved'] or Decimal('0.000')
        warehouse_hubs.append({
            'warehouse': wh,
            'on_hand': oh,
            'reserved': res,
            'available': oh - res,
        })

    low_stock_items = []
    for rm in RawMaterial.objects.select_related('unit', 'category').filter(is_active=True, reorder_level__gt=0):
        total_qty = Stock.objects.filter(raw_material=rm).aggregate(total=Sum('quantity'))['total'] or Decimal('0.000')
        if total_qty <= rm.reorder_level:
            low_stock_items.append({
                'item': rm,
                'current_stock': total_qty,
                'reorder_level': rm.reorder_level,
            })

    recent_movements = StockMovement.objects.select_related(
        'warehouse', 'internal_location', 'product', 'raw_material', 'created_by'
    ).all()[:12]

    return render(request, 'inventory/dashboard.html', {
        'active_app': 'inventory',
        'active_tab': 'dashboard',
        'total_products': total_products,
        'total_raw_materials': total_raw_materials,
        'total_warehouses': total_warehouses,
        'total_locations': total_locations,
        'total_on_hand': total_on_hand,
        'total_reserved': total_reserved,
        'warehouse_hubs': warehouse_hubs,
        'low_stock_items': low_stock_items,
        'recent_movements': recent_movements,
    })


@erp_access_required()
def products_materials_view(request):
    active_ui_tab = request.GET.get('tab', 'products')

    # --- EXCEL (.XLSX) EXPORT & TEMPLATE DOWNLOADS ---
    export_type = request.GET.get('export', '').strip()
    if export_type == 'products':
        headers = ['Reference ID', 'SKU / External Code', 'Product Name', 'Category', 'Location Code', 'Unit', 'Color', 'Standard Cost', 'Reorder Level', 'Status', 'Description']
        rows = [
            [
                p.reference_id, p.external_code, p.name, p.category.name,
                p.internal_location.code, p.unit.short_code, p.color,
                p.standard_cost, p.reorder_level,
                'Active' if p.is_active else 'Archived', p.description
            ]
            for p in Product.objects.select_related('category', 'internal_location', 'unit').all()
        ]
        return export_queryset_to_excel_csv('BSK_Finished_Products', headers, rows)

    elif export_type == 'products_template':
        headers = ['external_code', 'name', 'category_name', 'location_code', 'unit_code', 'color', 'standard_cost', 'reorder_level', 'description']
        rows = [['SKU-BP-01', 'Executive Laptop Backpack', 'Backpack', 'FG-01', 'pcs', 'Black', '850.00', '20', '15.6 inch padded laptop bag']]
        return export_queryset_to_excel_csv('Products_Import_Template', headers, rows)

    elif export_type == 'raw_materials':
        headers = ['Reference ID', 'Supplier Code', 'Material Name', 'Specification', 'Color', 'Category', 'Location Code', 'Unit', 'Unit Cost', 'Reorder Level', 'Status', 'Description']
        rows = [
            [
                r.reference_id, r.external_code, r.name, r.specification, r.color,
                r.category.name, r.internal_location.code, r.unit.short_code,
                r.unit_cost, r.reorder_level,
                'Active' if r.is_active else 'Archived', r.description
            ]
            for r in RawMaterial.objects.select_related('category', 'internal_location', 'unit').all()
        ]
        return export_queryset_to_excel_csv('BSK_Raw_Materials', headers, rows)

    elif export_type == 'raw_materials_template':
        headers = ['external_code', 'name', 'specification', 'color', 'category_name', 'location_code', 'unit_code', 'unit_cost', 'reorder_level', 'description']
        rows = [['FAB-1680D', '1680D Ballistic Nylon Fabric', '58 inch width, Waterproof PU', 'Black', 'Fabric', 'RM-01', 'yds', '320.00', '100', 'Heavy duty bag shell fabric']]
        return export_queryset_to_excel_csv('Raw_Materials_Import_Template', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        # --- BULK EXCEL IMPORT: PRODUCTS ---
        if form_type == 'import_products':
            rows = parse_uploaded_excel_csv(request.FILES.get('excel_file'))
            created_count = 0
            default_cat = Category.objects.filter(category_type='PRODUCT', is_active=True).first()
            default_loc = InternalLocation.objects.filter(is_active=True).first()
            default_unit = Unit.objects.filter(is_active=True).first()

            if not default_cat or not default_loc or not default_unit:
                messages.error(request, 'Create at least one Product Category, Internal Location, and Unit before importing.')
                return redirect('/inventory/products-materials/?tab=products')

            with transaction.atomic():
                for r in rows:
                    p_name = r.get('name', '').strip()
                    if not p_name:
                        continue
                    cat = Category.objects.filter(name__iexact=r.get('category_name', ''), category_type='PRODUCT').first() or default_cat
                    loc = InternalLocation.objects.filter(code__iexact=r.get('location_code', '')).first() or default_loc
                    unit = Unit.objects.filter(short_code__iexact=r.get('unit_code', '')).first() or default_unit
                    try:
                        cost = Decimal(r.get('standard_cost') or '0')
                        reorder = Decimal(r.get('reorder_level') or '0')
                    except (InvalidOperation, ValueError):
                        cost = Decimal('0')
                        reorder = Decimal('0')
                    Product.objects.create(
                        external_code=r.get('external_code', ''),
                        name=p_name,
                        category=cat,
                        internal_location=loc,
                        unit=unit,
                        color=r.get('color', ''),
                        standard_cost=max(cost, Decimal('0')),
                        reorder_level=max(reorder, Decimal('0')),
                        description=r.get('description', ''),
                    )
                    created_count += 1
            messages.success(request, f"Imported {created_count} Finished Product(s) from Excel.")
            return redirect('/inventory/products-materials/?tab=products')

        # --- BULK EXCEL IMPORT: RAW MATERIALS ---
        elif form_type == 'import_raw_materials':
            rows = parse_uploaded_excel_csv(request.FILES.get('excel_file'))
            created_count = 0
            default_cat = Category.objects.filter(category_type='RAW_MATERIAL', is_active=True).first()
            default_loc = InternalLocation.objects.filter(is_active=True).first()
            default_unit = Unit.objects.filter(is_active=True).first()

            if not default_cat or not default_loc or not default_unit:
                messages.error(request, 'Create at least one Raw Material Category, Internal Location, and Unit before importing.')
                return redirect('/inventory/products-materials/?tab=raw_materials')

            with transaction.atomic():
                for r in rows:
                    rm_name = r.get('name', '').strip()
                    if not rm_name:
                        continue
                    cat = Category.objects.filter(name__iexact=r.get('category_name', ''), category_type='RAW_MATERIAL').first() or default_cat
                    loc = InternalLocation.objects.filter(code__iexact=r.get('location_code', '')).first() or default_loc
                    unit = Unit.objects.filter(short_code__iexact=r.get('unit_code', '')).first() or default_unit
                    try:
                        cost = Decimal(r.get('unit_cost') or '0')
                        reorder = Decimal(r.get('reorder_level') or '0')
                    except (InvalidOperation, ValueError):
                        cost = Decimal('0')
                        reorder = Decimal('0')
                    RawMaterial.objects.create(
                        external_code=r.get('external_code', ''),
                        name=rm_name,
                        specification=r.get('specification', ''),
                        color=r.get('color', ''),
                        category=cat,
                        internal_location=loc,
                        unit=unit,
                        unit_cost=max(cost, Decimal('0')),
                        reorder_level=max(reorder, Decimal('0')),
                        description=r.get('description', ''),
                    )
                    created_count += 1
            messages.success(request, f"Imported {created_count} Raw Material(s) from Excel.")
            return redirect('/inventory/products-materials/?tab=raw_materials')

        elif form_type in ('add_product', 'edit_product'):
            prod_id = request.POST.get('prod_id', '').strip()
            name = request.POST.get('prod_name', '').strip()
            external_code = request.POST.get('prod_external_code', '').strip()
            color = request.POST.get('prod_color', '').strip()
            category_id = request.POST.get('prod_category_id', '').strip()
            location_id = request.POST.get('prod_location_id', '').strip()
            unit_id = request.POST.get('prod_unit_id', '').strip()
            cost_str = request.POST.get('prod_cost', '0').strip() or '0'
            reorder_str = request.POST.get('prod_reorder', '0').strip() or '0'
            description = request.POST.get('prod_description', '').strip()
            img_file = request.FILES.get('prod_image')

            img_err = validate_uploaded_image(img_file)
            if img_err:
                messages.error(request, img_err)
                return redirect('/inventory/products-materials/?tab=products')

            category = Category.objects.filter(id=int(category_id), category_type='PRODUCT', is_active=True).first() if category_id.isdigit() else None
            location = InternalLocation.objects.filter(id=int(location_id), is_active=True).first() if location_id.isdigit() else None
            unit = Unit.objects.filter(id=int(unit_id), is_active=True).first() if unit_id.isdigit() else None

            try:
                reorder_level = Decimal(reorder_str)
                standard_cost = Decimal(cost_str)
            except (InvalidOperation, ValueError):
                reorder_level = Decimal('-1')
                standard_cost = Decimal('-1')

            if not name or not category or not location or not unit or reorder_level < 0 or standard_cost < 0:
                messages.error(request, 'Please fill all required product fields with valid values.')
                return redirect('/inventory/products-materials/?tab=products')

            with transaction.atomic():
                if form_type == 'edit_product' and prod_id.isdigit():
                    prod = get_object_or_404(Product, id=int(prod_id))
                    prod.name = name
                    prod.external_code = external_code
                    prod.color = color
                    prod.category = category
                    prod.internal_location = location
                    prod.unit = unit
                    prod.standard_cost = standard_cost
                    prod.reorder_level = reorder_level
                    prod.description = description
                    if img_file:
                        prod.image = img_file
                    prod.save()
                    log_audit(request.user, 'UPDATE', 'Product', prod.id, str(prod))
                    messages.success(request, f"Product '{prod.reference_id}' updated successfully.")
                else:
                    prod = Product.objects.create(
                        name=name, external_code=external_code, color=color,
                        category=category, internal_location=location, unit=unit,
                        standard_cost=standard_cost, reorder_level=reorder_level,
                        description=description, image=img_file
                    )
                    log_audit(request.user, 'CREATE', 'Product', prod.id, str(prod))
                    messages.success(request, f"Product '{prod.reference_id} - {prod.name}' created successfully.")
            return redirect('/inventory/products-materials/?tab=products')

        elif form_type in ('archive_product', 'unarchive_product'):
            prod_id = request.POST.get('prod_id', '').strip()
            if prod_id.isdigit():
                prod = get_object_or_404(Product, id=int(prod_id))
                prod.is_active = (form_type == 'unarchive_product')
                prod.save(update_fields=['is_active', 'updated_at'])
                log_audit(request.user, 'RESTORE' if prod.is_active else 'ARCHIVE', 'Product', prod.id, str(prod))
                if prod.is_active:
                    messages.success(request, f"Product '{prod.reference_id}' restored to Active.")
                else:
                    messages.warning(request, f"Product '{prod.reference_id}' has been archived.")
            return redirect('/inventory/products-materials/?tab=products')

        elif form_type in ('add_raw_material', 'edit_raw_material'):
            raw_id = request.POST.get('raw_id', '').strip()
            name = request.POST.get('raw_name', '').strip()
            external_code = request.POST.get('raw_external_code', '').strip()
            color = request.POST.get('raw_color', '').strip()
            specification = request.POST.get('raw_specification', '').strip()
            category_id = request.POST.get('raw_category_id', '').strip()
            location_id = request.POST.get('raw_location_id', '').strip()
            unit_id = request.POST.get('raw_unit_id', '').strip()
            cost_str = request.POST.get('raw_cost', '0').strip() or '0'
            reorder_str = request.POST.get('raw_reorder', '0').strip() or '0'
            description = request.POST.get('raw_description', '').strip()
            img_file = request.FILES.get('raw_image')

            img_err = validate_uploaded_image(img_file)
            if img_err:
                messages.error(request, img_err)
                return redirect('/inventory/products-materials/?tab=raw_materials')

            category = Category.objects.filter(id=int(category_id), category_type='RAW_MATERIAL', is_active=True).first() if category_id.isdigit() else None
            location = InternalLocation.objects.filter(id=int(location_id), is_active=True).first() if location_id.isdigit() else None
            unit = Unit.objects.filter(id=int(unit_id), is_active=True).first() if unit_id.isdigit() else None

            try:
                reorder_level = Decimal(reorder_str)
                unit_cost = Decimal(cost_str)
            except (InvalidOperation, ValueError):
                reorder_level = Decimal('-1')
                unit_cost = Decimal('-1')

            if not name or not category or not location or not unit or reorder_level < 0 or unit_cost < 0:
                messages.error(request, 'Please fill all required raw material fields with valid values.')
                return redirect('/inventory/products-materials/?tab=raw_materials')

            with transaction.atomic():
                if form_type == 'edit_raw_material' and raw_id.isdigit():
                    rm = get_object_or_404(RawMaterial, id=int(raw_id))
                    rm.name = name
                    rm.external_code = external_code
                    rm.color = color
                    rm.specification = specification
                    rm.category = category
                    rm.internal_location = location
                    rm.unit = unit
                    rm.unit_cost = unit_cost
                    rm.reorder_level = reorder_level
                    rm.description = description
                    if img_file:
                        rm.image = img_file
                    rm.save()
                    log_audit(request.user, 'UPDATE', 'RawMaterial', rm.id, str(rm))
                    messages.success(request, f"Raw Material '{rm.reference_id}' updated successfully.")
                else:
                    rm = RawMaterial.objects.create(
                        name=name, external_code=external_code, color=color,
                        specification=specification, category=category,
                        internal_location=location, unit=unit, unit_cost=unit_cost,
                        reorder_level=reorder_level, description=description, image=img_file
                    )
                    log_audit(request.user, 'CREATE', 'RawMaterial', rm.id, str(rm))
                    messages.success(request, f"Raw Material '{rm.reference_id} - {rm.name}' created successfully.")
            return redirect('/inventory/products-materials/?tab=raw_materials')

        elif form_type in ('archive_raw_material', 'unarchive_raw_material'):
            raw_id = request.POST.get('raw_id', '').strip()
            if raw_id.isdigit():
                rm = get_object_or_404(RawMaterial, id=int(raw_id))
                rm.is_active = (form_type == 'unarchive_raw_material')
                rm.save(update_fields=['is_active', 'updated_at'])
                log_audit(request.user, 'RESTORE' if rm.is_active else 'ARCHIVE', 'RawMaterial', rm.id, str(rm))
                if rm.is_active:
                    messages.success(request, f"Raw Material '{rm.reference_id}' restored to Active.")
                else:
                    messages.warning(request, f"Raw Material '{rm.reference_id}' has been archived.")
            return redirect('/inventory/products-materials/?tab=raw_materials')

    products = Product.objects.select_related('category', 'unit', 'internal_location', 'internal_location__warehouse').all()
    raw_materials = RawMaterial.objects.select_related('category', 'unit', 'internal_location', 'internal_location__warehouse').all()

    return render(request, 'inventory/products_materials.html', {
        'active_app': 'inventory',
        'active_tab': 'products_materials',
        'active_ui_tab': active_ui_tab,
        'products': products,
        'raw_materials': raw_materials,
    })


@erp_access_required()
def stock_movements_transfers_view(request):
    active_ui_tab = request.GET.get('tab', 'movements')

    export_type = request.GET.get('export', '').strip()
    if export_type == 'movements':
        headers = ['Date & Time', 'Movement Type', 'Item Type', 'Item', 'Warehouse', 'Location', 'Quantity', 'Balance After', 'Reference Type', 'Reference ID', 'Notes']
        rows = [
            [
                m.created_at.strftime('%Y-%m-%d %H:%M'), m.movement_type, m.item_type,
                str(m.product if m.item_type == 'PRODUCT' else m.raw_material),
                m.warehouse.reference_id, m.internal_location.code,
                m.quantity, m.balance_after, m.reference_type, m.reference_id, m.notes
            ]
            for m in StockMovement.objects.select_related('warehouse', 'internal_location', 'product', 'raw_material').all()[:500]
        ]
        return export_queryset_to_excel_csv('BSK_Stock_Ledger', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'stock_entry':
            item_type = request.POST.get('item_type', '').strip()
            movement_type = request.POST.get('movement_type', '').strip()
            product_id = request.POST.get('product_id', '').strip()
            raw_material_id = request.POST.get('raw_material_id', '').strip()
            location_id = request.POST.get('location_id', '').strip()
            quantity_str = request.POST.get('quantity', '').strip()
            reference_id = request.POST.get('reference_id', '').strip() or 'MANUAL'
            notes = request.POST.get('notes', '').strip()

            product = Product.objects.filter(id=int(product_id), is_active=True).first() if product_id.isdigit() else None
            raw_material = RawMaterial.objects.filter(id=int(raw_material_id), is_active=True).first() if raw_material_id.isdigit() else None
            location = InternalLocation.objects.filter(id=int(location_id), is_active=True).first() if location_id.isdigit() else None

            try:
                qty = Decimal(quantity_str)
            except (InvalidOperation, ValueError):
                qty = Decimal('0')

            if not location or qty <= 0 or (item_type == 'PRODUCT' and not product) or (item_type == 'RAW_MATERIAL' and not raw_material):
                messages.error(request, 'Please select a valid item, location, and positive quantity.')
                return redirect('/inventory/stock-movements/?tab=movements')

            try:
                post_stock_movement(
                    movement_type=movement_type, item_type=item_type,
                    product=product if item_type == 'PRODUCT' else None,
                    raw_material=raw_material if item_type == 'RAW_MATERIAL' else None,
                    internal_location=location, quantity=qty,
                    reference_type='MANUAL_ENTRY', reference_id=reference_id,
                    notes=notes, user=request.user,
                )
                messages.success(request, f"Stock {movement_type} posted successfully.")
            except ValidationError as e:
                messages.error(request, str(e.message if hasattr(e, 'message') else e))
            return redirect('/inventory/stock-movements/?tab=movements')

        elif form_type == 'stock_transfer':
            item_type = request.POST.get('trf_item_type', '').strip()
            product_id = request.POST.get('trf_product_id', '').strip()
            raw_material_id = request.POST.get('trf_raw_material_id', '').strip()
            from_loc_id = request.POST.get('from_location_id', '').strip()
            to_loc_id = request.POST.get('to_location_id', '').strip()
            quantity_str = request.POST.get('trf_quantity', '').strip()
            notes = request.POST.get('trf_notes', '').strip()

            product = Product.objects.filter(id=int(product_id), is_active=True).first() if product_id.isdigit() else None
            raw_material = RawMaterial.objects.filter(id=int(raw_material_id), is_active=True).first() if raw_material_id.isdigit() else None
            from_loc = InternalLocation.objects.filter(id=int(from_loc_id), is_active=True).first() if from_loc_id.isdigit() else None
            to_loc = InternalLocation.objects.filter(id=int(to_loc_id), is_active=True).first() if to_loc_id.isdigit() else None

            try:
                qty = Decimal(quantity_str)
            except (InvalidOperation, ValueError):
                qty = Decimal('0')

            if not from_loc or not to_loc or qty <= 0 or (item_type == 'PRODUCT' and not product) or (item_type == 'RAW_MATERIAL' and not raw_material):
                messages.error(request, 'Please select valid item, source/destination locations, and positive quantity.')
                return redirect('/inventory/stock-movements/?tab=transfers')

            try:
                trf = execute_stock_transfer(
                    item_type=item_type,
                    product=product if item_type == 'PRODUCT' else None,
                    raw_material=raw_material if item_type == 'RAW_MATERIAL' else None,
                    from_location=from_loc, to_location=to_loc,
                    quantity=qty, notes=notes, user=request.user,
                )
                messages.success(request, f"Transfer '{trf.reference_id}' completed successfully.")
            except ValidationError as e:
                messages.error(request, str(e.message if hasattr(e, 'message') else e))
            return redirect('/inventory/stock-movements/?tab=transfers')

    movements = StockMovement.objects.select_related('warehouse', 'internal_location', 'product', 'raw_material', 'created_by').all()[:50]
    transfers = StockTransfer.objects.select_related('from_location', 'to_location', 'product', 'raw_material', 'created_by').order_by('-created_at')[:30]

    return render(request, 'inventory/stock_movements_transfers.html', {
        'active_app': 'inventory',
        'active_tab': 'stock_movements_transfers',
        'active_ui_tab': active_ui_tab,
        'movements': movements,
        'transfers': transfers,
    })


@erp_access_required()
def categories_units_view(request):
    active_ui_tab = request.GET.get('tab', 'categories')

    export_type = request.GET.get('export', '').strip()
    if export_type == 'categories':
        headers = ['Name', 'Category Type', 'Description', 'Status']
        rows = [[c.name, c.category_type, c.description, 'Active' if c.is_active else 'Archived'] for c in Category.objects.all()]
        return export_queryset_to_excel_csv('BSK_Categories', headers, rows)
    elif export_type == 'categories_template':
        headers = ['name', 'category_type', 'description']
        rows = [['Travel Duffel Bag', 'PRODUCT', 'Large travel & gym bags'], ['YKK Zipper', 'RAW_MATERIAL', 'All coil and metal zippers']]
        return export_queryset_to_excel_csv('Categories_Import_Template', headers, rows)
    elif export_type == 'units':
        headers = ['Unit Name', 'Short Code', 'Status']
        rows = [[u.name, u.short_code, 'Active' if u.is_active else 'Archived'] for u in Unit.objects.all()]
        return export_queryset_to_excel_csv('BSK_Units', headers, rows)
    elif export_type == 'units_template':
        headers = ['name', 'short_code']
        rows = [['Gross (144 pcs)', 'grs'], ['Square Feet', 'sqft']]
        return export_queryset_to_excel_csv('Units_Import_Template', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'import_categories':
            rows = parse_uploaded_excel_csv(request.FILES.get('excel_file'))
            count = 0
            with transaction.atomic():
                for r in rows:
                    c_name = r.get('name', '').strip()
                    c_type = r.get('category_type', 'PRODUCT').strip().upper()
                    if c_name and c_type in ('PRODUCT', 'RAW_MATERIAL'):
                        _, created = Category.objects.get_or_create(
                            name__iexact=c_name, category_type=c_type,
                            defaults={'name': c_name, 'category_type': c_type, 'description': r.get('description', '')}
                        )
                        if created:
                            count += 1
            messages.success(request, f"Imported {count} new Category record(s).")
            return redirect('/inventory/categories-units/?tab=categories')

        elif form_type == 'import_units':
            rows = parse_uploaded_excel_csv(request.FILES.get('excel_file'))
            count = 0
            with transaction.atomic():
                for r in rows:
                    u_name = r.get('name', '').strip()
                    u_code = r.get('short_code', '').strip()
                    if u_name and u_code and not Unit.objects.filter(short_code__iexact=u_code).exists():
                        Unit.objects.create(name=u_name, short_code=u_code)
                        count += 1
            messages.success(request, f"Imported {count} new Unit(s).")
            return redirect('/inventory/categories-units/?tab=units')

        elif form_type in ('add_category', 'edit_category'):
            cat_id = request.POST.get('cat_id', '').strip()
            name = request.POST.get('name', '').strip()
            category_type = request.POST.get('category_type', '').strip()
            description = request.POST.get('description', '').strip()

            if not name or category_type not in ('PRODUCT', 'RAW_MATERIAL'):
                messages.error(request, 'Valid Category Name and Type are required.')
                return redirect('/inventory/categories-units/?tab=categories')

            with transaction.atomic():
                if form_type == 'edit_category' and cat_id.isdigit():
                    cat = get_object_or_404(Category, id=int(cat_id))
                    cat.name = name
                    cat.category_type = category_type
                    cat.description = description
                    cat.save()
                    log_audit(request.user, 'UPDATE', 'Category', cat.id, str(cat))
                    messages.success(request, f"Category '{cat.name}' updated.")
                else:
                    if Category.objects.filter(name__iexact=name, category_type=category_type).exists():
                        messages.error(request, 'This category already exists.')
                        return redirect('/inventory/categories-units/?tab=categories')
                    cat = Category.objects.create(name=name, category_type=category_type, description=description)
                    log_audit(request.user, 'CREATE', 'Category', cat.id, str(cat))
                    messages.success(request, f"Category '{cat.name}' created.")
            return redirect('/inventory/categories-units/?tab=categories')

        elif form_type in ('archive_category', 'unarchive_category'):
            cat_id = request.POST.get('cat_id', '').strip()
            if cat_id.isdigit():
                cat = get_object_or_404(Category, id=int(cat_id))
                cat.is_active = (form_type == 'unarchive_category')
                cat.save(update_fields=['is_active'])
                log_audit(request.user, 'RESTORE' if cat.is_active else 'ARCHIVE', 'Category', cat.id, str(cat))
                if cat.is_active:
                    messages.success(request, f"Category '{cat.name}' restored.")
                else:
                    messages.warning(request, f"Category '{cat.name}' archived.")
            return redirect('/inventory/categories-units/?tab=categories')

        elif form_type in ('add_unit', 'edit_unit'):
            unit_id = request.POST.get('unit_id', '').strip()
            unit_name = request.POST.get('unit_name', '').strip()
            short_code = request.POST.get('short_code', '').strip()

            if not unit_name or not short_code:
                messages.error(request, 'Unit Name and Short Code are required.')
                return redirect('/inventory/categories-units/?tab=units')

            with transaction.atomic():
                if form_type == 'edit_unit' and unit_id.isdigit():
                    unit = get_object_or_404(Unit, id=int(unit_id))
                    unit.name = unit_name
                    unit.short_code = short_code
                    unit.save()
                    log_audit(request.user, 'UPDATE', 'Unit', unit.id, str(unit))
                    messages.success(request, f"Unit '{unit.name}' updated.")
                else:
                    if Unit.objects.filter(short_code__iexact=short_code).exists():
                        messages.error(request, 'This unit short code already exists.')
                        return redirect('/inventory/categories-units/?tab=units')
                    unit = Unit.objects.create(name=unit_name, short_code=short_code)
                    log_audit(request.user, 'CREATE', 'Unit', unit.id, str(unit))
                    messages.success(request, f"Unit '{unit.name}' created.")
            return redirect('/inventory/categories-units/?tab=units')

        elif form_type in ('archive_unit', 'unarchive_unit'):
            unit_id = request.POST.get('unit_id', '').strip()
            if unit_id.isdigit():
                unit = get_object_or_404(Unit, id=int(unit_id))
                unit.is_active = (form_type == 'unarchive_unit')
                unit.save(update_fields=['is_active'])
                log_audit(request.user, 'RESTORE' if unit.is_active else 'ARCHIVE', 'Unit', unit.id, str(unit))
                if unit.is_active:
                    messages.success(request, f"Unit '{unit.name}' restored.")
                else:
                    messages.warning(request, f"Unit '{unit.name}' archived.")
            return redirect('/inventory/categories-units/?tab=units')

        elif form_type == 'add_conversion':
            from_unit_id = request.POST.get('from_unit_id', '').strip()
            to_unit_id = request.POST.get('to_unit_id', '').strip()
            factor_str = request.POST.get('factor', '').strip()

            from_unit = Unit.objects.filter(id=int(from_unit_id), is_active=True).first() if from_unit_id.isdigit() else None
            to_unit = Unit.objects.filter(id=int(to_unit_id), is_active=True).first() if to_unit_id.isdigit() else None
            try:
                factor = Decimal(factor_str)
            except (InvalidOperation, ValueError):
                factor = Decimal('0')

            if not from_unit or not to_unit or from_unit.id == to_unit.id or factor <= 0:
                messages.error(request, 'Select two different valid units and a positive factor.')
                return redirect('/inventory/categories-units/?tab=units')

            if UnitConversion.objects.filter(from_unit=from_unit, to_unit=to_unit).exists():
                messages.error(request, 'Conversion between these units already exists.')
                return redirect('/inventory/categories-units/?tab=units')

            with transaction.atomic():
                conv = UnitConversion.objects.create(from_unit=from_unit, to_unit=to_unit, factor=factor)
                log_audit(request.user, 'CREATE', 'UnitConversion', conv.id, str(conv))
            messages.success(request, f"Unit conversion '{conv}' added.")
            return redirect('/inventory/categories-units/?tab=units')

    return render(request, 'inventory/categories_units.html', {
        'active_app': 'inventory',
        'active_tab': 'categories_units',
        'active_ui_tab': active_ui_tab,
        'product_categories': Category.objects.filter(category_type='PRODUCT').order_by('name'),
        'raw_categories': Category.objects.filter(category_type='RAW_MATERIAL').order_by('name'),
        'units': Unit.objects.all().order_by('name'),
        'conversions': UnitConversion.objects.select_related('from_unit', 'to_unit').all(),
    })


@erp_access_required()
def warehouses_stock_view(request):
    active_ui_tab = request.GET.get('tab', 'warehouses')

    export_type = request.GET.get('export', '').strip()
    if export_type == 'stock':
        headers = ['Item Type', 'Item', 'Warehouse', 'Location Code', 'On Hand', 'Reserved', 'Available', 'Unit']
        rows = [
            [
                s.item_type,
                str(s.product if s.item_type == 'PRODUCT' else s.raw_material),
                s.warehouse.reference_id, s.internal_location.code,
                s.quantity, s.reserved_quantity, s.available_quantity,
                s.product.unit.short_code if s.item_type == 'PRODUCT' else s.raw_material.unit.short_code
            ]
            for s in Stock.objects.select_related('warehouse', 'internal_location', 'product', 'product__unit', 'raw_material', 'raw_material__unit').all()
        ]
        return export_queryset_to_excel_csv('BSK_Live_Stock_Balances', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type in ('add_warehouse', 'edit_warehouse'):
            wh_id = request.POST.get('wh_id', '').strip()
            name = request.POST.get('wh_name', '').strip()
            address = request.POST.get('wh_address', '').strip()

            if not name:
                messages.error(request, 'Warehouse name is required.')
                return redirect('/inventory/warehouses-stock/?tab=warehouses')

            with transaction.atomic():
                if form_type == 'edit_warehouse' and wh_id.isdigit():
                    wh = get_object_or_404(Warehouse, id=int(wh_id))
                    wh.name = name
                    wh.address = address
                    wh.save()
                    log_audit(request.user, 'UPDATE', 'Warehouse', wh.id, str(wh))
                    messages.success(request, f"Warehouse '{wh.reference_id}' updated.")
                else:
                    if Warehouse.objects.filter(name__iexact=name).exists():
                        messages.error(request, 'A warehouse with this name already exists.')
                        return redirect('/inventory/warehouses-stock/?tab=warehouses')
                    wh = Warehouse.objects.create(name=name, address=address)
                    log_audit(request.user, 'CREATE', 'Warehouse', wh.id, str(wh))
                    messages.success(request, f"Warehouse '{wh.reference_id} - {wh.name}' created.")
            return redirect('/inventory/warehouses-stock/?tab=warehouses')

        elif form_type in ('archive_warehouse', 'unarchive_warehouse'):
            wh_id = request.POST.get('wh_id', '').strip()
            if wh_id.isdigit():
                wh = get_object_or_404(Warehouse, id=int(wh_id))
                wh.is_active = (form_type == 'unarchive_warehouse')
                wh.save(update_fields=['is_active'])
                log_audit(request.user, 'RESTORE' if wh.is_active else 'ARCHIVE', 'Warehouse', wh.id, str(wh))
                if wh.is_active:
                    messages.success(request, f"Warehouse '{wh.reference_id}' restored.")
                else:
                    messages.warning(request, f"Warehouse '{wh.reference_id}' archived.")
            return redirect('/inventory/warehouses-stock/?tab=warehouses')

        elif form_type in ('add_location', 'edit_location'):
            loc_id = request.POST.get('loc_id', '').strip()
            warehouse_id = request.POST.get('warehouse_id', '').strip()
            code = request.POST.get('loc_code', '').strip().upper()
            name = request.POST.get('loc_name', '').strip()
            description = request.POST.get('loc_description', '').strip()

            wh = Warehouse.objects.filter(id=int(warehouse_id), is_active=True).first() if warehouse_id.isdigit() else None
            if not wh or not code or not name:
                messages.error(request, 'Warehouse, Location Code, and Name are required.')
                return redirect('/inventory/warehouses-stock/?tab=warehouses')

            with transaction.atomic():
                if form_type == 'edit_location' and loc_id.isdigit():
                    loc = get_object_or_404(InternalLocation, id=int(loc_id))
                    loc.warehouse = wh
                    loc.code = code
                    loc.name = name
                    loc.description = description
                    loc.save()
                    log_audit(request.user, 'UPDATE', 'InternalLocation', loc.id, str(loc))
                    messages.success(request, f"Location '{loc.code}' updated.")
                else:
                    if InternalLocation.objects.filter(warehouse=wh, code__iexact=code).exists():
                        messages.error(request, 'This location code already exists in the selected warehouse.')
                        return redirect('/inventory/warehouses-stock/?tab=warehouses')
                    loc = InternalLocation.objects.create(warehouse=wh, code=code, name=name, description=description)
                    log_audit(request.user, 'CREATE', 'InternalLocation', loc.id, str(loc))
                    messages.success(request, f"Internal location '{loc}' created.")
            return redirect('/inventory/warehouses-stock/?tab=warehouses')

        elif form_type in ('archive_location', 'unarchive_location'):
            loc_id = request.POST.get('loc_id', '').strip()
            if loc_id.isdigit():
                loc = get_object_or_404(InternalLocation, id=int(loc_id))
                loc.is_active = (form_type == 'unarchive_location')
                loc.save(update_fields=['is_active'])
                log_audit(request.user, 'RESTORE' if loc.is_active else 'ARCHIVE', 'InternalLocation', loc.id, str(loc))
                if loc.is_active:
                    messages.success(request, f"Location '{loc.code}' restored.")
                else:
                    messages.warning(request, f"Location '{loc.code}' archived.")
            return redirect('/inventory/warehouses-stock/?tab=warehouses')

    return render(request, 'inventory/warehouses_stock.html', {
        'active_app': 'inventory',
        'active_tab': 'warehouses_stock',
        'active_ui_tab': active_ui_tab,
        'warehouses': Warehouse.objects.prefetch_related('locations').all(),
        'locations': InternalLocation.objects.select_related('warehouse').all(),
        'stock_records': Stock.objects.select_related(
            'warehouse', 'internal_location', 'product', 'product__unit', 'raw_material', 'raw_material__unit'
        ).order_by('warehouse__reference_id', 'internal_location__code'),
    })