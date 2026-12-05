from decimal import Decimal
from django.db import models
from django.contrib.auth import get_user_model
from core.models import Country, Currency
from core.services import generate_reference_id
from inventory.models import Product
from core.image_utils import convert_image_to_webp

User = get_user_model()


class Customer(models.Model):
    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    name = models.CharField(max_length=180, db_index=True)
    company_name = models.CharField(max_length=200, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    country = models.ForeignKey(Country, on_delete=models.PROTECT, null=True, blank=True, related_name='customers')
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, null=True, blank=True, related_name='customers')
    image = models.ImageField(upload_to='sales/customers/', null=True, blank=True)
    address = models.TextField(blank=True)
    tax_id = models.CharField(max_length=80, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('CUS', default_prefix='CUS', include_year=False, padding=5)
        if self.image:
            convert_image_to_webp(self.image, quality=82, max_size=(800, 800))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.name}"


class Lead(models.Model):
    STATUS_CHOICES = [
        ('NEW', 'New'),
        ('CONTACTED', 'Contacted'),
        ('QUALIFIED', 'Qualified'),
        ('CONVERTED', 'Converted to Customer'),
        ('LOST', 'Cancelled / Lost'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    name = models.CharField(max_length=180, db_index=True)
    company_name = models.CharField(max_length=200, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    country = models.ForeignKey(Country, on_delete=models.PROTECT, null=True, blank=True, related_name='leads')
    source = models.CharField(max_length=100, blank=True, help_text="e.g. Trade Fair, Website, Referral")
    target_bag_types = models.CharField(max_length=200, blank=True, help_text="e.g. Backpack, School Bag, Duffel")
    estimated_quantity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    estimated_value = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    next_followup_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='NEW', db_index=True)
    notes = models.TextField(blank=True)
    lost_reason = models.TextField(blank=True, help_text="Reason if lead is cancelled or lost")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('LED', default_prefix='LED', include_year=False, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.name}"


class BagDesign(models.Model):
    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('ACTIVE', 'Active'),
        ('ARCHIVED', 'Archived'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    name = models.CharField(max_length=200, db_index=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='bag_designs')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ACTIVE', db_index=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('DSG', default_prefix='DSG', include_year=False, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.name}"


class BagDesignVersion(models.Model):
    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('APPROVED', 'Approved'),
        ('OBSOLETE', 'Obsolete'),
    ]

    design = models.ForeignKey(BagDesign, on_delete=models.PROTECT, related_name='versions')
    version_number = models.PositiveIntegerField(default=1)
    version_code = models.CharField(max_length=40, unique=True, editable=False, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='APPROVED', db_index=True)
    change_note = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('design', 'version_number')
        ordering = ['-version_number']

    def save(self, *args, **kwargs):
        if not self.version_code:
            v_str = str(self.version_number).zfill(2)
            self.version_code = f"{self.design.reference_id}-V{v_str}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.version_code} ({self.design.name})"


class DesignSpecification(models.Model):
    design_version = models.OneToOneField(BagDesignVersion, on_delete=models.CASCADE, related_name='specification')
    dimensions = models.CharField(max_length=150, blank=True)
    material_specification = models.TextField(blank=True)
    color_specification = models.CharField(max_length=200, blank=True)
    fabric_type = models.CharField(max_length=150, blank=True)
    zipper_specification = models.CharField(max_length=200, blank=True)
    pocket_details = models.TextField(blank=True)
    logo_branding = models.CharField(max_length=200, blank=True)
    stitching_requirements = models.TextField(blank=True)
    accessories = models.TextField(blank=True)
    packaging_instructions = models.TextField(blank=True)
    design_notes = models.TextField(blank=True)

    def __str__(self):
        return f"Spec for {self.design_version.version_code}"


class DesignAttachment(models.Model):
    ATTACHMENT_TYPES = [
        ('FRONT_VIEW', 'Front View'),
        ('BACK_VIEW', 'Back View'),
        ('SIDE_VIEW', 'Side View'),
        ('TECHNICAL_DRAWING', 'Technical Drawing'),
        ('ARTWORK', 'Logo / Artwork'),
        ('OTHER', 'Other Document'),
    ]

    design_version = models.ForeignKey(BagDesignVersion, on_delete=models.PROTECT, related_name='attachments')
    attachment_type = models.CharField(max_length=30, choices=ATTACHMENT_TYPES, default='FRONT_VIEW')
    file = models.FileField(upload_to='designs/attachments/')
    file_name = models.CharField(max_length=255, blank=True)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_at']

    def save(self, *args, **kwargs):
        if self.file:
            convert_image_to_webp(self.file, quality=82, max_size=(1400, 1400))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.design_version.version_code} - {self.get_attachment_type_display()}"


class Quotation(models.Model):
    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('SENT', 'Sent to Customer'),
        ('ACCEPTED', 'Accepted'),
        ('REJECTED', 'Rejected'),
        ('EXPIRED', 'Expired'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name='quotations')
    quotation_date = models.DateField()
    valid_until = models.DateField(null=True, blank=True)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name='quotations')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='DRAFT', db_index=True)
    subtotal = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    discount_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    tax_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    grand_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('QTN', default_prefix='QTN', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.customer.name}"


class QuotationLine(models.Model):
    quotation = models.ForeignKey(Quotation, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    bag_design = models.ForeignKey(BagDesign, on_delete=models.PROTECT)
    design_version = models.ForeignKey(BagDesignVersion, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=14, decimal_places=2)
    unit_price = models.DecimalField(max_digits=14, decimal_places=2)
    discount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    tax_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    line_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    color = models.CharField(max_length=80, blank=True)
    size = models.CharField(max_length=80, blank=True)
    custom_requirements = models.TextField(blank=True)
    delivery_date = models.DateField(null=True, blank=True)

    def __str__(self):
        return f"{self.quotation.reference_id} | {self.design_version.version_code} x {self.quantity}"


class SalesOrder(models.Model):
    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('CONFIRMED', 'Confirmed'),
        ('IN_PRODUCTION', 'In Production'),
        ('PARTIALLY_SHIPPED', 'Partially Shipped'),
        ('COMPLETED', 'Completed'),
        ('CANCELLED', 'Cancelled'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name='sales_orders')
    quotation = models.ForeignKey(Quotation, on_delete=models.SET_NULL, null=True, blank=True, related_name='sales_orders')
    order_date = models.DateField()
    expected_delivery_date = models.DateField(null=True, blank=True)
    payment_terms = models.CharField(max_length=150, blank=True)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name='sales_orders')
    shipping_destination = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=25, choices=STATUS_CHOICES, default='DRAFT', db_index=True)
    subtotal = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    discount_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    tax_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    grand_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    notes = models.TextField(blank=True)
    cancellation_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('SO', default_prefix='SO', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.customer.name}"


class SalesOrderLine(models.Model):
    SAMPLE_STATUS_CHOICES = [
        ('NOT_REQUIRED', 'Not Required'),
        ('PENDING', 'Pending Approval'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
    ]

    LINE_STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('IN_PRODUCTION', 'In Production'),
        ('READY', 'Ready for Shipment'),
        ('PARTIALLY_SHIPPED', 'Partially Shipped'),
        ('SHIPPED', 'Shipped'),
        ('CANCELLED', 'Cancelled'),
    ]

    sales_order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    bag_design = models.ForeignKey(BagDesign, on_delete=models.PROTECT)
    design_version = models.ForeignKey(BagDesignVersion, on_delete=models.PROTECT)
    specification_snapshot = models.JSONField(default=dict, blank=True)
    quantity = models.DecimalField(max_digits=14, decimal_places=2)
    unit_price = models.DecimalField(max_digits=14, decimal_places=2)
    discount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    tax_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    line_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    color = models.CharField(max_length=80, blank=True)
    size = models.CharField(max_length=80, blank=True)
    custom_requirements = models.TextField(blank=True)
    artwork_reference = models.CharField(max_length=150, blank=True)
    require_sample_approval = models.BooleanField(default=True)
    sample_approval_status = models.CharField(max_length=20, choices=SAMPLE_STATUS_CHOICES, default='PENDING', db_index=True)
    delivery_date = models.DateField(null=True, blank=True)
    line_status = models.CharField(max_length=25, choices=LINE_STATUS_CHOICES, default='PENDING', db_index=True)

    def __str__(self):
        return f"{self.sales_order.reference_id} | {self.design_version.version_code} ({self.quantity} pcs)"


class SampleRequest(models.Model):
    STATUS_CHOICES = [
        ('DESIGN_SUBMISSION', 'Design Submission'),
        ('FACTORY_REVIEW', 'Factory Review'),
        ('SAMPLE_PRODUCTION', 'Sample Production'),
        ('INTERNAL_INSPECTION', 'Internal Inspection'),
        ('CLIENT_SUBMISSION', 'Client Submission'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
        ('REVISION_REQUIRED', 'Revision Required'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.PROTECT, null=True, blank=True, related_name='sample_requests')
    sales_order_line = models.ForeignKey(SalesOrderLine, on_delete=models.PROTECT, null=True, blank=True, related_name='sample_requests')
    bag_design = models.ForeignKey(BagDesign, on_delete=models.PROTECT, related_name='sample_requests')
    design_version = models.ForeignKey(BagDesignVersion, on_delete=models.PROTECT, related_name='sample_requests')
    sample_quantity = models.PositiveIntegerField(default=1)
    sample_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    sample_date = models.DateField()
    submitted_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='DESIGN_SUBMISSION', db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('SMP', default_prefix='SMP', include_year=False, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.design_version.version_code}"


class SampleRevision(models.Model):
    sample_request = models.ForeignKey(SampleRequest, on_delete=models.CASCADE, related_name='revisions')
    revision_number = models.PositiveIntegerField(default=1)
    client_feedback = models.TextField()
    action_taken = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('sample_request', 'revision_number')
        ordering = ['-revision_number']

    def __str__(self):
        return f"{self.sample_request.reference_id} - Rev {self.revision_number}"


class SampleApproval(models.Model):
    APPROVAL_CHOICES = [
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
    ]

    sample_request = models.OneToOneField(SampleRequest, on_delete=models.CASCADE, related_name='approval')
    approval_status = models.CharField(max_length=20, choices=APPROVAL_CHOICES)
    approval_note = models.TextField(blank=True)
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    approval_date = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.sample_request.reference_id} - {self.approval_status}"


class DeliveryPlan(models.Model):
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, related_name='delivery_plans')
    sales_order_line = models.ForeignKey(SalesOrderLine, on_delete=models.CASCADE, related_name='delivery_plans')
    planned_date = models.DateField()
    planned_quantity = models.DecimalField(max_digits=14, decimal_places=2)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['planned_date']

    def __str__(self):
        return f"{self.sales_order.reference_id} Plan ({self.planned_date}: {self.planned_quantity})"