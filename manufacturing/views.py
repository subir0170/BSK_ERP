from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from core.permissions import erp_access_required
from core.services import log_audit
from core.excel_utils import export_queryset_to_excel_csv
from inventory.models import RawMaterial, InternalLocation, Unit
from sales.models import BagDesignVersion, SalesOrder
from .models import (
    BillOfMaterials, BOMLine, ProductionOrder,
    FloorMaterialRequest, FloorMaterialRequestLine, DailyProductionLog
)
from .services import (
    approve_floor_material_request,
    issue_floor_material_request,
    record_daily_production_log,
)


def _parse_date(date_str, fallback=None):
    if not date_str:
        return fallback
    try:
        return datetime.strptime(date_str.strip(), '%Y-%m-%d').date()
    except ValueError:
        return fallback


@erp_access_required()
def dashboard_view(request):
    active_boms = BillOfMaterials.objects.filter(is_active=True).count()
    active_wos = ProductionOrder.objects.exclude(status__in=('COMPLETED', 'CANCELLED')).count()
    pending_admin_reqs = FloorMaterialRequest.objects.filter(status='PENDING_ADMIN').count()
    pending_wh_reqs = FloorMaterialRequest.objects.filter(status='APPROVED_FOR_WAREHOUSE').count()

    agg = ProductionOrder.objects.exclude(status='CANCELLED').aggregate(
        total_target=Sum('target_quantity'),
        total_completed=Sum('completed_quantity'),
        total_rejected=Sum('rejected_quantity'),
    )
    total_target = agg['total_target'] or Decimal('0.00')
    total_completed = agg['total_completed'] or Decimal('0.00')
    total_rejected = agg['total_rejected'] or Decimal('0.00')

    recent_wos = ProductionOrder.objects.select_related(
        'bom', 'product', 'design_version', 'sales_order', 'destination_location'
    ).all()[:8]
    recent_daily_logs = DailyProductionLog.objects.select_related(
        'production_order', 'production_order__product', 'recorded_by'
    ).all()[:8]

    return render(request, 'manufacturing/dashboard.html', {
        'active_app': 'manufacturing',
        'active_tab': 'dashboard',
        'active_boms': active_boms,
        'active_wos': active_wos,
        'pending_admin_reqs': pending_admin_reqs,
        'pending_wh_reqs': pending_wh_reqs,
        'total_target': total_target,
        'total_completed': total_completed,
        'total_rejected': total_rejected,
        'recent_wos': recent_wos,
        'recent_daily_logs': recent_daily_logs,
    })


@erp_access_required()
def work_orders_production_view(request):
    active_ui_tab = request.GET.get('tab', 'work_orders')

    # --- NATIVE EXCEL (.XLSX) EXPORTS ---
    export_type = request.GET.get('export', '').strip()
    if export_type == 'work_orders':
        headers = [
            'Work Order ID', 'BOM ID', 'Design Version', 'Product', 'Sales Order',
            'Production Line', 'Start Date', 'Due Date', 'Total Target',
            'Daily Capacity', 'Good Produced', 'Remaining Left', 'Damaged Qty', 'Status'
        ]
        rows = [
            [
                wo.reference_id, wo.bom.reference_id, wo.design_version.version_code,
                wo.product.name, wo.sales_order.reference_id if wo.sales_order else 'Stock Order',
                wo.production_line, wo.start_date.strftime('%Y-%m-%d'),
                wo.due_date.strftime('%Y-%m-%d') if wo.due_date else '',
                wo.target_quantity, wo.daily_target_capacity,
                wo.completed_quantity, wo.remaining_quantity,
                wo.rejected_quantity, wo.get_status_display()
            ]
            for wo in ProductionOrder.objects.select_related('bom', 'design_version', 'product', 'sales_order').all()
        ]
        return export_queryset_to_excel_csv('BSK_Production_Work_Orders', headers, rows)

    elif export_type == 'daily_logs':
        headers = ['Date', 'Work Order', 'Product', 'Shift', 'Good Bags Produced', 'Damaged Bags', 'Damage Reason', 'Floor Notes']
        rows = [
            [
                dl.log_date.strftime('%Y-%m-%d'), dl.production_order.reference_id,
                dl.production_order.product.name, dl.shift_name,
                dl.good_bags_produced, dl.damaged_bags, dl.damage_reason, dl.floor_notes
            ]
            for dl in DailyProductionLog.objects.select_related('production_order', 'production_order__product').all()
        ]
        return export_queryset_to_excel_csv('BSK_Daily_Production_Reports', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        # 1. ADMIN / HR ASSIGNS WORK ORDER TO PRODUCTION MANAGER
        if form_type == 'add_wo':
            bom_id = request.POST.get('wo_bom_id', '').strip()
            so_id = request.POST.get('wo_so_id', '').strip()
            loc_id = request.POST.get('wo_location_id', '').strip()
            qty_str = request.POST.get('wo_target_qty', '0').strip() or '0'
            daily_cap_str = request.POST.get('wo_daily_capacity', '100').strip() or '100'
            prod_line = request.POST.get('wo_line', 'Line-01 (Main Bag Floor)').strip()
            start_date = _parse_date(request.POST.get('wo_start_date'), date.today())
            due_date = _parse_date(request.POST.get('wo_due_date'))
            notes = request.POST.get('wo_notes', '').strip()

            bom = BillOfMaterials.objects.select_related('product', 'design_version').filter(id=int(bom_id), is_active=True).first() if bom_id.isdigit() else None
            sales_order = SalesOrder.objects.filter(id=int(so_id)).first() if so_id.isdigit() else None
            dest_loc = InternalLocation.objects.filter(id=int(loc_id), is_active=True).first() if loc_id.isdigit() else None

            try:
                target_qty = Decimal(qty_str)
                daily_cap = Decimal(daily_cap_str)
            except (InvalidOperation, ValueError):
                target_qty = Decimal('0')
                daily_cap = Decimal('100')

            if not bom or not dest_loc or target_qty <= 0:
                messages.error(request, 'Valid BOM Recipe, Finished Goods Location, and Target Quantity > 0 are required.')
                return redirect('/manufacturing/work-orders/?tab=work_orders')

            with transaction.atomic():
                wo = ProductionOrder.objects.create(
                    bom=bom,
                    sales_order=sales_order,
                    product=bom.product,
                    design_version=bom.design_version,
                    target_quantity=target_qty,
                    daily_target_capacity=max(daily_cap, Decimal('1.00')),
                    production_line=prod_line or 'Line-01 (Main Bag Floor)',
                    start_date=start_date,
                    due_date=due_date,
                    destination_location=dest_loc,
                    status='ASSIGNED',
                    notes=notes,
                    created_by=request.user,
                )
                log_audit(request.user, 'ASSIGN_WO', 'ProductionOrder', wo.id, wo.reference_id)
            messages.success(request, f"Work Order '{wo.reference_id}' ({target_qty} pcs) assigned to Production Manager!")
            return redirect('/manufacturing/work-orders/?tab=work_orders')

        # 2. PRODUCTION MANAGER / ADMIN SENDS DAILY / BATCH RAW MATERIAL REQUEST TO ADMIN/HR
        elif form_type == 'create_fmr':
            wo_id = request.POST.get('fmr_wo_id', '').strip()
            req_date = _parse_date(request.POST.get('fmr_date'), date.today())
            batch_bags_str = request.POST.get('fmr_batch_bags', '100').strip() or '100'
            pm_notes = request.POST.get('fmr_pm_notes', '').strip()

            wo = ProductionOrder.objects.filter(id=int(wo_id)).first() if wo_id.isdigit() else None
            if not wo:
                messages.error(request, 'Invalid Work Order selected.')
                return redirect('/manufacturing/work-orders/?tab=work_orders')

            try:
                batch_bags = max(Decimal(batch_bags_str), Decimal('1.00'))
            except (InvalidOperation, ValueError):
                batch_bags = Decimal('100.00')

            mat_ids = request.POST.getlist('fmr_raw_material_id[]')
            unit_ids = request.POST.getlist('fmr_unit_id[]')
            req_qtys = request.POST.getlist('fmr_req_qty[]')
            remarks_list = request.POST.getlist('fmr_remarks[]')

            valid_lines = []
            for idx, m_id in enumerate(mat_ids):
                if not m_id or not m_id.isdigit():
                    continue
                rm = RawMaterial.objects.select_related('unit').filter(id=int(m_id), is_active=True).first()
                if not rm:
                    continue

                raw_u_id = unit_ids[idx].strip() if idx < len(unit_ids) and unit_ids[idx] else ''
                selected_unit = (
                    Unit.objects.filter(id=int(raw_u_id), is_active=True).first()
                    if raw_u_id.isdigit() else rm.unit
                )

                try:
                    q_val = Decimal(req_qtys[idx] if idx < len(req_qtys) and req_qtys[idx] else '0')
                except (InvalidOperation, ValueError):
                    continue
                if q_val <= 0:
                    continue

                line_note = remarks_list[idx].strip() if idx < len(remarks_list) else ''
                unit_label = (selected_unit.short_code or selected_unit.name) if selected_unit else ''
                if unit_label and unit_label.lower() not in line_note.lower():
                    line_note = f"{line_note} [Unit: {unit_label}]".strip()

                valid_lines.append({
                    'raw_material': rm,
                    'requested_quantity': q_val,
                    'remarks': line_note,
                })

            if not valid_lines:
                messages.error(request, 'Please specify at least one Raw Material with quantity > 0.')
                return redirect('/manufacturing/work-orders/?tab=work_orders')

            with transaction.atomic():
                fmr = FloorMaterialRequest.objects.create(
                    production_order=wo,
                    request_date=req_date,
                    batch_bag_quantity=batch_bags,
                    status='PENDING_ADMIN',
                    pm_notes=pm_notes,
                    requested_by=request.user,
                )
                for l in valid_lines:
                    FloorMaterialRequestLine.objects.create(
                        request=fmr,
                        raw_material=l['raw_material'],
                        requested_quantity=l['requested_quantity'],
                        remarks=l['remarks'],
                    )
                log_audit(request.user, 'CREATE_FMR', 'FloorMaterialRequest', fmr.id, fmr.reference_id)
            messages.success(request, f"Material Request '{fmr.reference_id}' sent to Admin/HR with live stock check!")
            return redirect('/manufacturing/work-orders/?tab=requests')

        # 3. ADMIN / HR APPROVES OR REJECTS MATERIAL REQUEST
        elif form_type == 'admin_fmr_decision':
            fmr_id = request.POST.get('dec_fmr_id', '').strip()
            decision = request.POST.get('dec_action', 'APPROVE').strip()
            admin_notes = request.POST.get('dec_admin_notes', '').strip()

            if fmr_id.isdigit():
                fmr = get_object_or_404(FloorMaterialRequest, id=int(fmr_id))
                if decision == 'REJECT':
                    fmr.status = 'REJECTED'
                    fmr.admin_notes = admin_notes
                    fmr.approved_by = request.user
                    fmr.save(update_fields=['status', 'admin_notes', 'approved_by'])
                    messages.warning(request, f"Material Request '{fmr.reference_id}' rejected.")
                else:
                    try:
                        approve_floor_material_request(floor_request=fmr, admin_notes=admin_notes, user=request.user)
                        messages.success(request, f"Request '{fmr.reference_id}' approved and forwarded to Warehouse Manager!")
                    except ValidationError as e:
                        messages.error(request, str(e.message if hasattr(e, 'message') else e))
            return redirect('/manufacturing/work-orders/?tab=requests')

        # 4. WAREHOUSE MANAGER ISSUES APPROVED MATERIALS TO PRODUCTION LINE (STOCK OUT)
        elif form_type == 'warehouse_issue_fmr':
            fmr_id = request.POST.get('fmr_id', '').strip()
            if fmr_id.isdigit():
                fmr = get_object_or_404(FloorMaterialRequest, id=int(fmr_id))
                try:
                    issue_floor_material_request(floor_request=fmr, user=request.user)
                    messages.success(request, f"Materials for '{fmr.reference_id}' issued to Production Line & deducted from Inventory!")
                except ValidationError as e:
                    messages.error(request, str(e.message if hasattr(e, 'message') else e))
            return redirect('/manufacturing/work-orders/?tab=requests')

        # 5. DAY-END PRODUCTION OUTPUT & DAMAGE LOG (DEDUCTS FROM TARGET + ADDS GOOD BAGS TO FG STOCK)
        elif form_type == 'record_daily_output':
            wo_id = request.POST.get('day_wo_id', '').strip()
            log_date = _parse_date(request.POST.get('day_log_date'), date.today())
            shift_name = request.POST.get('day_shift', 'Day Shift').strip()
            good_str = request.POST.get('day_good_bags', '0').strip() or '0'
            dmg_str = request.POST.get('day_damaged_bags', '0').strip() or '0'
            dmg_reason = request.POST.get('day_damage_reason', '').strip()
            floor_notes = request.POST.get('day_floor_notes', '').strip()

            if wo_id.isdigit():
                wo = get_object_or_404(ProductionOrder, id=int(wo_id))
                try:
                    good_qty = Decimal(good_str)
                    dmg_qty = Decimal(dmg_str)
                    record_daily_production_log(
                        production_order=wo,
                        log_date=log_date,
                        shift_name=shift_name,
                        good_bags=good_qty,
                        damaged_bags=dmg_qty,
                        damage_reason=dmg_reason,
                        floor_notes=floor_notes,
                        user=request.user,
                    )
                    wo.refresh_from_db()
                    messages.success(
                        request,
                        f"Day-End Output saved: +{good_qty} Good Bags added to Stock ({wo.remaining_quantity} pcs remaining on {wo.reference_id})!"
                    )
                except (InvalidOperation, ValueError):
                    messages.error(request, 'Please enter valid numeric quantities.')
                except ValidationError as e:
                    messages.error(request, str(e.message if hasattr(e, 'message') else e))
            return redirect('/manufacturing/work-orders/?tab=daily_logs')

    work_orders = ProductionOrder.objects.select_related(
        'bom', 'product', 'design_version', 'sales_order', 'destination_location', 'destination_location__warehouse'
    ).prefetch_related('bom__lines', 'bom__lines__raw_material', 'bom__lines__raw_material__unit', 'bom__lines__unit').all()

    material_requests = FloorMaterialRequest.objects.select_related(
        'production_order', 'production_order__product', 'requested_by', 'approved_by', 'issued_by'
    ).prefetch_related('lines', 'lines__raw_material', 'lines__raw_material__unit').all()

    daily_logs = DailyProductionLog.objects.select_related(
        'production_order', 'production_order__product', 'production_order__design_version', 'recorded_by'
    ).all()

    units = Unit.objects.filter(is_active=True).order_by('name')

    return render(request, 'manufacturing/work_orders_production.html', {
        'active_app': 'manufacturing',
        'active_tab': 'work_orders_production',
        'active_ui_tab': active_ui_tab,
        'work_orders': work_orders,
        'material_requests': material_requests,
        'daily_logs': daily_logs,
        'units': units,
        'today_str': date.today().strftime('%Y-%m-%d'),
    })


@erp_access_required()
def bom_recipes_view(request):
    if request.GET.get('export') == 'boms':
        headers = [
            'BOM ID', 'BOM Name', 'Product', 'Design Version',
            'Est. Material Cost/Bag', 'Labor Cost/Bag', 'Overhead/Bag',
            'SMV (Mins)', 'Materials Count', 'Status'
        ]
        rows = [
            [
                b.reference_id, b.name, b.product.name, b.design_version.version_code,
                b.estimated_material_cost_per_unit, b.labor_cost_per_unit,
                b.overhead_cost_per_unit, b.estimated_smv, b.lines.count(),
                'Active' if b.is_active else 'Archived'
            ]
            for b in BillOfMaterials.objects.select_related('product', 'design_version').prefetch_related('lines', 'lines__raw_material').all()
        ]
        return export_queryset_to_excel_csv('BSK_Bill_Of_Materials', headers, rows)

    if request.method == 'POST':
        form_type = request.POST.get('form_type')

        if form_type == 'add_bom':
            name = request.POST.get('bom_name', '').strip()
            ver_id = request.POST.get('bom_version_id', '').strip()
            labor_str = request.POST.get('bom_labor', '0').strip() or '0'
            overhead_str = request.POST.get('bom_overhead', '0').strip() or '0'
            smv_str = request.POST.get('bom_smv', '0').strip() or '0'
            notes = request.POST.get('bom_notes', '').strip()

            version = BagDesignVersion.objects.select_related('design', 'design__product').filter(id=int(ver_id), is_active=True).first() if ver_id.isdigit() else None
            if not name or not version:
                messages.error(request, 'BOM Name and Bag Design Version are required.')
                return redirect('manufacturing:bom_recipes')

            try:
                labor_cost = max(Decimal(labor_str), Decimal('0.00'))
                overhead_cost = max(Decimal(overhead_str), Decimal('0.00'))
                smv_val = max(Decimal(smv_str), Decimal('0.00'))
            except (InvalidOperation, ValueError):
                labor_cost = Decimal('0.00')
                overhead_cost = Decimal('0.00')
                smv_val = Decimal('0.00')

            mat_ids = request.POST.getlist('bom_raw_material_id[]')
            unit_ids = request.POST.getlist('bom_unit_id[]')
            qtys = request.POST.getlist('bom_qty_per_unit[]')
            wastages = request.POST.getlist('bom_wastage[]')
            placements = request.POST.getlist('bom_placement[]')

            valid_lines = []
            for idx, m_id in enumerate(mat_ids):
                if not m_id or not m_id.isdigit():
                    continue
                rm = RawMaterial.objects.select_related('unit').filter(id=int(m_id), is_active=True).first()
                if not rm:
                    continue

                raw_unit_id = unit_ids[idx].strip() if idx < len(unit_ids) and unit_ids[idx] else ''
                selected_unit = (
                    Unit.objects.filter(id=int(raw_unit_id), is_active=True).first()
                    if raw_unit_id.isdigit() else rm.unit
                )

                try:
                    q_val = Decimal(qtys[idx] if idx < len(qtys) and qtys[idx] else '0')
                    w_val = Decimal(wastages[idx] if idx < len(wastages) and wastages[idx] else '3')
                except (InvalidOperation, ValueError):
                    continue
                if q_val <= 0:
                    continue
                valid_lines.append({
                    'raw_material': rm,
                    'unit': selected_unit or rm.unit,
                    'quantity_per_unit': q_val,
                    'wastage_percent': max(w_val, Decimal('0.00')),
                    'part_placement': placements[idx].strip() if idx < len(placements) else '',
                })

            if not valid_lines:
                messages.error(request, 'Add at least one Raw Material line with consumption > 0 per bag.')
                return redirect('manufacturing:bom_recipes')

            with transaction.atomic():
                bom = BillOfMaterials.objects.create(
                    name=name, product=version.design.product,
                    design_version=version, labor_cost_per_unit=labor_cost,
                    overhead_cost_per_unit=overhead_cost, estimated_smv=smv_val,
                    notes=notes, created_by=request.user,
                )
                for l in valid_lines:
                    BOMLine.objects.create(
                        bom=bom,
                        raw_material=l['raw_material'],
                        unit=l['unit'],
                        quantity_per_unit=l['quantity_per_unit'],
                        wastage_percent=l['wastage_percent'],
                        part_placement=l['part_placement'],
                    )
                log_audit(request.user, 'CREATE', 'BillOfMaterials', bom.id, bom.reference_id)
            messages.success(request, f"BOM '{bom.reference_id}' created with {len(valid_lines)} material component(s).")
            return redirect('manufacturing:bom_recipes')

        elif form_type in ('archive_bom', 'unarchive_bom'):
            bom_id = request.POST.get('bom_id', '').strip()
            if bom_id.isdigit():
                bom = get_object_or_404(BillOfMaterials, id=int(bom_id))
                bom.is_active = (form_type == 'unarchive_bom')
                bom.save(update_fields=['is_active', 'updated_at'])
                log_audit(request.user, 'RESTORE' if bom.is_active else 'ARCHIVE', 'BillOfMaterials', bom.id, str(bom))
                if bom.is_active:
                    messages.success(request, f"BOM '{bom.reference_id}' restored to Active.")
                else:
                    messages.warning(request, f"BOM '{bom.reference_id}' archived.")
            return redirect('manufacturing:bom_recipes')

    boms = BillOfMaterials.objects.select_related('product', 'design_version').prefetch_related(
        'lines', 'lines__raw_material', 'lines__raw_material__unit', 'lines__unit'
    ).all()
    units = Unit.objects.filter(is_active=True).order_by('name')

    return render(request, 'manufacturing/bom_recipes.html', {
        'active_app': 'manufacturing',
        'active_tab': 'bom_recipes',
        'boms': boms,
        'units': units,
    })