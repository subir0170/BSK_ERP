from decimal import Decimal
from django.db import models
from django.db.models import Sum
from django.contrib.auth import get_user_model
from core.services import generate_reference_id
from inventory.models import Product, RawMaterial, InternalLocation, Stock, Unit
from sales.models import BagDesignVersion, SalesOrder

User = get_user_model()


class BillOfMaterials(models.Model):
    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    name = models.CharField(max_length=200, db_index=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='boms')
    design_version = models.ForeignKey(BagDesignVersion, on_delete=models.PROTECT, related_name='boms')
    labor_cost_per_unit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    overhead_cost_per_unit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    estimated_smv = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('BOM', default_prefix='BOM', include_year=False, padding=5)
        super().save(*args, **kwargs)

    @property
    def estimated_material_cost_per_unit(self):
        total = Decimal('0.00')
        for line in self.lines.select_related('raw_material').all():
            total += line.net_quantity_per_bag * line.raw_material.unit_cost
        return total.quantize(Decimal('0.01'))

    def __str__(self):
        return f"{self.reference_id} - {self.name}"


class BOMLine(models.Model):
    SECTION_CHOICES = [
        ('BODY_FABRIC', 'Main Body & Lining Fabric'),
        ('ZIPPER_SLIDER', 'Zippers & Sliders'),
        ('WEBBING_STRAP', 'Webbing, Straps & Padding'),
        ('HARDWARE_BUCKLE', 'Buckles, D-Rings & Rivets'),
        ('THREAD_LABEL', 'Sewing Thread, Labels & Hangtags'),
        ('PACKAGING', 'Polybag & Master Carton'),
    ]

    bom = models.ForeignKey(BillOfMaterials, on_delete=models.CASCADE, related_name='lines')
    section = models.CharField(max_length=30, choices=SECTION_CHOICES, default='BODY_FABRIC')
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, null=True, blank=True)
    quantity_per_unit = models.DecimalField(max_digits=14, decimal_places=4)
    wastage_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('3.00'))
    part_placement = models.CharField(max_length=150, blank=True)

    @property
    def display_unit(self):
        return self.unit or self.raw_material.unit

    @property
    def net_quantity_per_bag(self):
        multiplier = Decimal('1.00') + (self.wastage_percent / Decimal('100.00'))
        return (self.quantity_per_unit * multiplier).quantize(Decimal('0.0001'))

    def __str__(self):
        u_code = self.display_unit.short_code if self.display_unit else ''
        return f"{self.bom.reference_id} | {self.raw_material.name} ({self.quantity_per_unit} {u_code}/bag)"


class ProductionOrder(models.Model):
    STAGE_CHOICES = [
        ('ASSIGNED', 'Assigned to Production Manager'),
        ('IN_PROGRESS', 'In Production (Daily Output Active)'),
        ('COMPLETED', 'Completed (Target Met)'),
        ('CANCELLED', 'Cancelled'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    bom = models.ForeignKey(BillOfMaterials, on_delete=models.PROTECT, related_name='production_orders')
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name='production_orders')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='production_orders')
    design_version = models.ForeignKey(BagDesignVersion, on_delete=models.PROTECT, related_name='production_orders')
    target_quantity = models.DecimalField(max_digits=14, decimal_places=2)
    daily_target_capacity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('100.00'), help_text="Expected bags/day")
    completed_quantity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    rejected_quantity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    production_line = models.CharField(max_length=100, default='Line-01 (Main Bag Floor)')
    start_date = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    destination_location = models.ForeignKey(InternalLocation, on_delete=models.PROTECT, help_text="Finished Goods Store location")
    status = models.CharField(max_length=25, choices=STAGE_CHOICES, default='ASSIGNED', db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('WO', default_prefix='WO', include_year=True, padding=5)
        super().save(*args, **kwargs)

    @property
    def remaining_quantity(self):
        return max(self.target_quantity - self.completed_quantity, Decimal('0.00'))

    def __str__(self):
        return f"{self.reference_id} - {self.design_version.version_code} ({self.completed_quantity}/{self.target_quantity})"


class FloorMaterialRequest(models.Model):
    """
    Daily / Batch Raw Material Request sent by Production Manager -> Approved by Admin/HR -> Issued by Warehouse Manager.
    """
    STATUS_CHOICES = [
        ('PENDING_ADMIN', 'Pending Admin / HR Approval'),
        ('APPROVED_FOR_WAREHOUSE', 'Approved (Waiting Warehouse Issue)'),
        ('ISSUED_TO_LINE', 'Issued to Production Line'),
        ('REJECTED', 'Rejected by Admin'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    production_order = models.ForeignKey(ProductionOrder, on_delete=models.CASCADE, related_name='material_requests')
    request_date = models.DateField()
    batch_bag_quantity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('100.00'), help_text="Bags planned for this daily request")
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='PENDING_ADMIN', db_index=True)
    pm_notes = models.TextField(blank=True, help_text="Production Manager notes")
    admin_notes = models.TextField(blank=True, help_text="Admin / HR approval or procurement note")
    requested_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='pm_material_requests')
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_floor_requests')
    issued_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='issued_floor_requests')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('FMR', default_prefix='FMR', include_year=True, padding=5)
        super().save(*args, **kwargs)

    @property
    def has_stock_shortage(self):
        return any(line.shortage_quantity > 0 for line in self.lines.all())

    def __str__(self):
        return f"{self.reference_id} ({self.production_order.reference_id})"


class FloorMaterialRequestLine(models.Model):
    request = models.ForeignKey(FloorMaterialRequest, on_delete=models.CASCADE, related_name='lines')
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT)
    requested_quantity = models.DecimalField(max_digits=14, decimal_places=3)
    issued_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal('0.000'))
    remarks = models.CharField(max_length=200, blank=True)

    @property
    def current_available_stock(self):
        agg = Stock.objects.filter(raw_material=self.raw_material).aggregate(
            oh=Sum('quantity'), res=Sum('reserved_quantity')
        )
        oh = agg['oh'] or Decimal('0.000')
        res = agg['res'] or Decimal('0.000')
        return max(oh - res, Decimal('0.000'))

    @property
    def shortage_quantity(self):
        avail = self.current_available_stock
        if avail >= self.requested_quantity:
            return Decimal('0.000')
        return (self.requested_quantity - avail).quantize(Decimal('0.001'))

    def __str__(self):
        return f"{self.request.reference_id} | {self.raw_material.name}: {self.requested_quantity}"


class DailyProductionLog(models.Model):
    """
    Day-End Output Report entered by Production Manager (Good Bags + Damaged Bags + Damage Reason).
    Automatically deducts Good Bags from Remaining Target and adds to Finished Goods Inventory.
    """
    production_order = models.ForeignKey(ProductionOrder, on_delete=models.CASCADE, related_name='daily_logs')
    log_date = models.DateField()
    shift_name = models.CharField(max_length=60, default='Day Shift')
    good_bags_produced = models.DecimalField(max_digits=14, decimal_places=2)
    damaged_bags = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    damage_reason = models.TextField(blank=True, help_text="e.g. Zipper alignment defect, needle skip, fabric stain")
    floor_notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-log_date', '-created_at']

    def __str__(self):
        return f"{self.production_order.reference_id} ({self.log_date}): +{self.good_bags_produced} Good, {self.damaged_bags} Damaged"