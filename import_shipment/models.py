from decimal import Decimal
from django.db import models
from django.contrib.auth import get_user_model
from core.models import Currency
from core.services import generate_reference_id
from inventory.models import Product, InternalLocation
from sales.models import Customer, SalesOrder, SalesOrderLine, BagDesignVersion

User = get_user_model()


class CommercialInvoice(models.Model):
    INCOTERMS_CHOICES = [
        ('FOB', 'FOB (Free On Board)'),
        ('CIF', 'CIF (Cost, Insurance & Freight)'),
        ('CFR', 'CFR (Cost & Freight)'),
        ('EXW', 'EXW (Ex-Works / Factory)'),
        ('DDP', 'DDP (Delivered Duty Paid)'),
    ]

    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('ISSUED', 'Issued / Finalized'),
        ('PAID', 'Payment Received'),
        ('CANCELLED', 'Cancelled'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.PROTECT, related_name='commercial_invoices')
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name='commercial_invoices')
    invoice_date = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT)

    # Professional Export & Trade Fields
    lc_contract_no = models.CharField(max_length=120, blank=True, help_text="Master L/C No. or Sales Contract Ref")
    incoterms = models.CharField(max_length=20, choices=INCOTERMS_CHOICES, default='FOB')
    payment_terms = models.CharField(max_length=150, blank=True, help_text="e.g. Irrevocable L/C at Sight, 30% TT + 70% Balance")
    port_of_loading = models.CharField(max_length=120, default='Chattogram Port, Bangladesh')
    port_of_discharge = models.CharField(max_length=120, blank=True, help_text="e.g. Hamburg Port, Germany / Los Angeles, USA")
    country_of_origin = models.CharField(max_length=80, default='Bangladesh')
    hs_code_default = models.CharField(max_length=40, default='4202.92.00', help_text="HS Code for Bags & Backpacks")

    subtotal = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    discount_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    freight_insurance = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))
    grand_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ISSUED', db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('INV', default_prefix='INV', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.customer.name}"


class CommercialInvoiceLine(models.Model):
    invoice = models.ForeignKey(CommercialInvoice, on_delete=models.CASCADE, related_name='lines')
    sales_order_line = models.ForeignKey(SalesOrderLine, on_delete=models.PROTECT, null=True, blank=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    design_version = models.ForeignKey(BagDesignVersion, on_delete=models.PROTECT)
    description = models.CharField(max_length=255)
    hs_code = models.CharField(max_length=40, default='4202.92.00')
    quantity = models.DecimalField(max_digits=14, decimal_places=2)
    unit_price = models.DecimalField(max_digits=14, decimal_places=2)
    line_total = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0.00'))

    def __str__(self):
        return f"{self.invoice.reference_id} | {self.description} ({self.quantity} pcs)"


class PackingList(models.Model):
    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    invoice = models.OneToOneField(CommercialInvoice, on_delete=models.CASCADE, related_name='packing_list')
    packing_date = models.DateField()
    total_cartons = models.PositiveIntegerField(default=0)
    total_pieces = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    total_net_weight_kg = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    total_gross_weight_kg = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    total_cbm = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'), help_text="Total Cubic Meter volume")
    shipping_marks = models.TextField(blank=True, help_text="Carton side & main shipping marks")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('PKL', default_prefix='PKL', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} ({self.invoice.reference_id})"


class PackingListCarton(models.Model):
    packing_list = models.ForeignKey(PackingList, on_delete=models.CASCADE, related_name='cartons')
    carton_range = models.CharField(max_length=60, help_text="e.g. CTN 01 - 25")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    design_version = models.ForeignKey(BagDesignVersion, on_delete=models.PROTECT)
    carton_count = models.PositiveIntegerField(default=1)
    pcs_per_carton = models.PositiveIntegerField(default=20)
    total_pcs = models.DecimalField(max_digits=14, decimal_places=2)
    net_weight_kg = models.DecimalField(max_digits=12, decimal_places=2)
    gross_weight_kg = models.DecimalField(max_digits=12, decimal_places=2)
    carton_dimensions_cm = models.CharField(max_length=80, default='60 x 45 x 40 cm')

    def __str__(self):
        return f"{self.packing_list.reference_id} | {self.carton_range} ({self.total_pcs} pcs)"


class ShipmentDispatch(models.Model):
    SHIPPING_MODES = [
        ('SEA_FCL', 'Sea Freight (FCL Container)'),
        ('SEA_LCL', 'Sea Freight (LCL)'),
        ('AIR_CARGO', 'Air Cargo / Express'),
        ('LOCAL_TRUCK', 'Local Covered Van / Truck'),
    ]

    STATUS_CHOICES = [
        ('PREPARING', 'Preparing Dispatch'),
        ('DISPATCHED', 'Dispatched (Stock Deducted)'),
        ('IN_TRANSIT', 'In Transit / On Vessel'),
        ('DELIVERED', 'Delivered to Buyer'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    invoice = models.ForeignKey(CommercialInvoice, on_delete=models.PROTECT, related_name='shipments')
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.PROTECT, related_name='shipments')
    source_location = models.ForeignKey(InternalLocation, on_delete=models.PROTECT, help_text="Finished Goods rack from which bags ship")
    dispatch_date = models.DateField()
    shipping_mode = models.CharField(max_length=25, choices=SHIPPING_MODES, default='SEA_FCL')
    carrier_forwarder = models.CharField(max_length=150, blank=True, help_text="e.g. Maersk Line, MSC, DHL")
    bl_awb_number = models.CharField(max_length=100, blank=True, help_text="Bill of Lading (B/L) or Airway Bill (AWB) No.")
    container_vehicle_no = models.CharField(max_length=100, blank=True)
    etd_date = models.DateField(null=True, blank=True, help_text="Estimated Time of Departure")
    eta_date = models.DateField(null=True, blank=True, help_text="Estimated Time of Arrival")
    status = models.CharField(max_length=25, choices=STATUS_CHOICES, default='PREPARING', db_index=True)
    stock_deducted = models.BooleanField(default=False)
    notes = models.TextField(blank=True)
    dispatched_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('SHP', default_prefix='SHP', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} ({self.invoice.reference_id})"