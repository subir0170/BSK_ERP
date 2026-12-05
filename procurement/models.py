from decimal import Decimal
from django.db import models
from django.contrib.auth import get_user_model
from core.models import Country, Currency
from core.services import generate_reference_id
from inventory.models import RawMaterial, InternalLocation
from sales.models import SalesOrder

User = get_user_model()


class Supplier(models.Model):
    SUPPLIER_TYPES = [
        ('LOCAL', 'Local Supplier'),
        ('IMPORT', 'International / Import Vendor'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    name = models.CharField(max_length=200, db_index=True)
    contact_person = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    supplier_type = models.CharField(max_length=20, choices=SUPPLIER_TYPES, default='LOCAL', db_index=True)
    material_specialty = models.CharField(max_length=200, blank=True)
    country = models.ForeignKey(Country, on_delete=models.PROTECT, null=True, blank=True, related_name='suppliers')
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, null=True, blank=True, related_name='suppliers')
    payment_terms = models.CharField(max_length=150, blank=True)
    lead_time_days = models.PositiveIntegerField(default=7)
    tax_bin_no = models.CharField(max_length=80, blank=True)
    bank_details = models.TextField(blank=True)
    address = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('SUP', default_prefix='SUP', include_year=False, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.name}"


class MaterialRequisition(models.Model):
    PRIORITY_CHOICES = [
        ('NORMAL', 'Normal'),
        ('URGENT', 'Urgent'),
        ('CRITICAL', 'Critical / Line Stop'),
    ]

    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('SUBMITTED', 'Submitted for Approval'),
        ('APPROVED', 'Approved'),
        ('PO_CREATED', 'PO Created'),
        ('REJECTED', 'Rejected'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    department = models.CharField(max_length=100, default='Production & Cutting')
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name='material_requisitions')
    requisition_date = models.DateField()
    required_by_date = models.DateField(null=True, blank=True)
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default='NORMAL', db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='APPROVED', db_index=True)
    notes = models.TextField(blank=True)
    requested_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('MR', default_prefix='MR', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} ({self.department})"


class MaterialRequisitionLine(models.Model):
    requisition = models.ForeignKey(MaterialRequisition, on_delete=models.CASCADE, related_name='lines')
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT)
    required_quantity = models.DecimalField(max_digits=14, decimal_places=3)
    estimated_unit_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    remarks = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f"{self.requisition.reference_id} | {self.raw_material.name} ({self.required_quantity})"


# --- NEW: MULTI-VENDOR RFQ & ADMIN AWARDING ---
class RequestForQuotation(models.Model):
    STATUS_CHOICES = [
        ('OPEN', 'Open for Vendor Quotes'),
        ('AWARDED', 'Awarded to Winner'),
        ('CANCELLED', 'Cancelled'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    title = models.CharField(max_length=200, help_text="e.g. Q4 Ballistic Nylon & YKK Zipper Tender")
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name='rfqs')
    rfq_date = models.DateField()
    submission_deadline = models.DateField(null=True, blank=True)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name='rfqs')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='OPEN', db_index=True)
    awarded_vendor_quote = models.ForeignKey('VendorQuotation', on_delete=models.SET_NULL, null=True, blank=True, related_name='awarded_rfqs')
    award_reason = models.TextField(blank=True, help_text="Admin note explaining why this vendor won")
    awarded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='awarded_rfqs')
    awarded_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('RFQ', default_prefix='RFQ', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.title}"


class RFQLine(models.Model):
    rfq = models.ForeignKey(RequestForQuotation, on_delete=models.CASCADE, related_name='lines')
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT)
    required_quantity = models.DecimalField(max_digits=14, decimal_places=3)
    target_spec = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"{self.rfq.reference_id} | {self.raw_material.name} ({self.required_quantity})"


class VendorQuotation(models.Model):
    STATUS_CHOICES = [
        ('SUBMITTED', 'Quote Submitted'),
        ('WINNER', 'Awarded Winner'),
        ('NOT_SELECTED', 'Not Selected'),
    ]

    rfq = models.ForeignKey(RequestForQuotation, on_delete=models.CASCADE, related_name='vendor_quotes')
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name='rfq_quotes')
    vendor_quote_ref = models.CharField(max_length=80, blank=True, help_text="Vendor's own quotation number")
    total_quoted_amount = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    promised_delivery_date = models.DateField(null=True, blank=True)
    delivery_days = models.PositiveIntegerField(default=7)
    payment_terms = models.CharField(max_length=150, blank=True)
    vendor_notes = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='SUBMITTED', db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('rfq', 'supplier')
        ordering = ['total_quoted_amount', 'delivery_days']

    def __str__(self):
        return f"{self.rfq.reference_id} | {self.supplier.name}: {self.total_quoted_amount}"


class VendorQuotationLine(models.Model):
    vendor_quote = models.ForeignKey(VendorQuotation, on_delete=models.CASCADE, related_name='lines')
    rfq_line = models.ForeignKey(RFQLine, on_delete=models.CASCADE, related_name='vendor_prices')
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT)
    unit_price = models.DecimalField(max_digits=14, decimal_places=2)
    line_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))

    def __str__(self):
        return f"{self.vendor_quote.supplier.name} - {self.raw_material.name}: {self.unit_price}"


class PurchaseOrder(models.Model):
    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('ISSUED', 'Issued to Supplier'),
        ('PARTIALLY_RECEIVED', 'Partially Received'),
        ('RECEIVED', 'Fully Received'),
        ('CANCELLED', 'Cancelled'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name='purchase_orders')
    rfq = models.ForeignKey(RequestForQuotation, on_delete=models.SET_NULL, null=True, blank=True, related_name='purchase_orders')
    requisition = models.ForeignKey(MaterialRequisition, on_delete=models.SET_NULL, null=True, blank=True, related_name='purchase_orders')
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name='purchase_orders')
    order_date = models.DateField()
    expected_delivery_date = models.DateField(null=True, blank=True)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name='purchase_orders')
    payment_terms = models.CharField(max_length=150, blank=True)
    incoterms = models.CharField(max_length=60, blank=True)
    shipping_mode = models.CharField(max_length=60, blank=True)
    status = models.CharField(max_length=25, choices=STATUS_CHOICES, default='DRAFT', db_index=True)
    subtotal = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    discount_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    tax_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    grand_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('PO', default_prefix='PO', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.supplier.name}"


class PurchaseOrderLine(models.Model):
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name='lines')
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT)
    ordered_quantity = models.DecimalField(max_digits=14, decimal_places=3)
    received_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal('0.000'))
    unit_price = models.DecimalField(max_digits=14, decimal_places=2)
    discount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    tax_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    line_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    specification_note = models.CharField(max_length=255, blank=True)

    @property
    def pending_quantity(self):
        return max(self.ordered_quantity - self.received_quantity, Decimal('0.000'))

    def __str__(self):
        return f"{self.purchase_order.reference_id} | {self.raw_material.name} ({self.ordered_quantity})"


class GoodsReceiptNote(models.Model):
    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('CONFIRMED', 'Confirmed (Stock Posted)'),
        ('CANCELLED', 'Cancelled'),
    ]

    QC_CHOICES = [
        ('PASSED', 'QC Passed'),
        ('CONDITIONAL', 'Conditional Pass'),
        ('PENDING', 'Pending QC'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name='grns')
    receipt_date = models.DateField()
    challan_number = models.CharField(max_length=100, blank=True)
    vehicle_number = models.CharField(max_length=80, blank=True)
    qc_status = models.CharField(max_length=20, choices=QC_CHOICES, default='PASSED')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='DRAFT', db_index=True)
    notes = models.TextField(blank=True)
    received_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('GRN', default_prefix='GRN', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} ({self.purchase_order.reference_id})"


class GoodsReceiptLine(models.Model):
    grn = models.ForeignKey(GoodsReceiptNote, on_delete=models.CASCADE, related_name='lines')
    po_line = models.ForeignKey(PurchaseOrderLine, on_delete=models.PROTECT, related_name='grn_lines')
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT)
    destination_location = models.ForeignKey(InternalLocation, on_delete=models.PROTECT)
    received_quantity = models.DecimalField(max_digits=14, decimal_places=3)
    rejected_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal('0.000'))
    batch_lot_no = models.CharField(max_length=80, blank=True)

    def __str__(self):
        return f"{self.grn.reference_id} | {self.raw_material.name}: +{self.received_quantity}"