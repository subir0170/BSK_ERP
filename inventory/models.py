from decimal import Decimal
from django.db import models
from django.contrib.auth import get_user_model
from core.services import generate_reference_id
from core.image_utils import convert_image_to_webp

User = get_user_model()


class Category(models.Model):
    CATEGORY_TYPES = [
        ('PRODUCT', 'Finished Product'),
        ('RAW_MATERIAL', 'Raw Material'),
    ]

    name = models.CharField(max_length=120, db_index=True)
    category_type = models.CharField(max_length=20, choices=CATEGORY_TYPES, db_index=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "Categories"
        unique_together = ('name', 'category_type')
        ordering = ['category_type', 'name']

    def __str__(self):
        return f"{self.name} ({self.get_category_type_display()})"


class Unit(models.Model):
    name = models.CharField(max_length=60, unique=True, db_index=True)
    short_code = models.CharField(max_length=15, unique=True, db_index=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f"{self.name} ({self.short_code})"


class UnitConversion(models.Model):
    from_unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name='conversions_from')
    to_unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name='conversions_to')
    factor = models.DecimalField(max_digits=14, decimal_places=6, help_text="1 from_unit = factor * to_unit")
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ('from_unit', 'to_unit')

    def __str__(self):
        return f"1 {self.from_unit.short_code} = {self.factor} {self.to_unit.short_code}"


class Warehouse(models.Model):
    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    name = models.CharField(max_length=150, unique=True)
    address = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['reference_id']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('WH', default_prefix='WH', include_year=False, padding=3)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.name}"


class InternalLocation(models.Model):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name='locations')
    name = models.CharField(max_length=120, db_index=True)
    code = models.CharField(max_length=40, db_index=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('warehouse', 'code')
        ordering = ['warehouse__reference_id', 'code']

    def __str__(self):
        return f"{self.warehouse.reference_id} / {self.code} - {self.name}"


class Product(models.Model):
    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    external_code = models.CharField(max_length=60, blank=True, db_index=True, help_text="Buyer / Catalog / SKU Code")
    name = models.CharField(max_length=200, db_index=True)
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        limit_choices_to={'category_type': 'PRODUCT'},
        related_name='products'
    )
    internal_location = models.ForeignKey(InternalLocation, on_delete=models.PROTECT, related_name='products')
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name='products')
    color = models.CharField(max_length=60, blank=True)
    standard_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    image = models.ImageField(upload_to='inventory/products/', null=True, blank=True)
    description = models.TextField(blank=True)
    reorder_level = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal('0.000'))
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('PRD', default_prefix='PRD', include_year=False, padding=5)
        if self.image:
            convert_image_to_webp(self.image, quality=82, max_size=(1000, 1000))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.name}"


class RawMaterial(models.Model):
    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    external_code = models.CharField(max_length=60, blank=True, db_index=True, help_text="Supplier / Mill Reference Code")
    name = models.CharField(max_length=200, db_index=True)
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        limit_choices_to={'category_type': 'RAW_MATERIAL'},
        related_name='raw_materials'
    )
    internal_location = models.ForeignKey(InternalLocation, on_delete=models.PROTECT, related_name='raw_materials')
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name='raw_materials')
    color = models.CharField(max_length=60, blank=True)
    specification = models.CharField(max_length=150, blank=True, help_text="e.g. 600D, 58 inch width, #5 Nylon")
    unit_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    image = models.ImageField(upload_to='inventory/raw_materials/', null=True, blank=True)
    description = models.TextField(blank=True)
    reorder_level = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal('0.000'))
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('RAW', default_prefix='RAW', include_year=False, padding=5)
        if self.image:
            convert_image_to_webp(self.image, quality=82, max_size=(1000, 1000))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id} - {self.name}"


class Stock(models.Model):
    ITEM_TYPES = [
        ('PRODUCT', 'Finished Product'),
        ('RAW_MATERIAL', 'Raw Material'),
    ]

    item_type = models.CharField(max_length=20, choices=ITEM_TYPES, db_index=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, null=True, blank=True, related_name='stock_records')
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT, null=True, blank=True, related_name='stock_records')
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name='stock_records')
    internal_location = models.ForeignKey(InternalLocation, on_delete=models.PROTECT, related_name='stock_records')
    quantity = models.DecimalField(max_digits=16, decimal_places=3, default=Decimal('0.000'))
    reserved_quantity = models.DecimalField(max_digits=16, decimal_places=3, default=Decimal('0.000'))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['product', 'warehouse', 'internal_location'],
                condition=models.Q(product__isnull=False),
                name='unique_product_stock_per_location'
            ),
            models.UniqueConstraint(
                fields=['raw_material', 'warehouse', 'internal_location'],
                condition=models.Q(raw_material__isnull=False),
                name='unique_raw_material_stock_per_location'
            ),
        ]

    @property
    def available_quantity(self):
        return self.quantity - self.reserved_quantity

    def __str__(self):
        item = self.product if self.item_type == 'PRODUCT' else self.raw_material
        return f"{item} @ {self.internal_location.code}: {self.quantity}"


class StockMovement(models.Model):
    MOVEMENT_TYPES = [
        ('IN', 'Stock In'),
        ('OUT', 'Stock Out'),
        ('TRANSFER_IN', 'Transfer In'),
        ('TRANSFER_OUT', 'Transfer Out'),
        ('ADJUSTMENT', 'Adjustment'),
    ]

    ITEM_TYPES = [
        ('PRODUCT', 'Finished Product'),
        ('RAW_MATERIAL', 'Raw Material'),
    ]

    movement_type = models.CharField(max_length=20, choices=MOVEMENT_TYPES, db_index=True)
    item_type = models.CharField(max_length=20, choices=ITEM_TYPES, db_index=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, null=True, blank=True, related_name='movements')
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT, null=True, blank=True, related_name='movements')
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name='movements')
    internal_location = models.ForeignKey(InternalLocation, on_delete=models.PROTECT, related_name='movements')
    quantity = models.DecimalField(max_digits=16, decimal_places=3)
    balance_after = models.DecimalField(max_digits=16, decimal_places=3)
    reference_type = models.CharField(max_length=50, db_index=True)
    reference_id = models.CharField(max_length=100, db_index=True)
    posting_key = models.CharField(max_length=150, unique=True, null=True, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.movement_type} {self.quantity} ({self.reference_type}:{self.reference_id})"


class StockTransfer(models.Model):
    ITEM_TYPES = [
        ('PRODUCT', 'Finished Product'),
        ('RAW_MATERIAL', 'Raw Material'),
    ]

    reference_id = models.CharField(max_length=30, unique=True, editable=False, db_index=True)
    item_type = models.CharField(max_length=20, choices=ITEM_TYPES)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, null=True, blank=True)
    raw_material = models.ForeignKey(RawMaterial, on_delete=models.PROTECT, null=True, blank=True)
    from_location = models.ForeignKey(InternalLocation, on_delete=models.PROTECT, related_name='transfers_out')
    to_location = models.ForeignKey(InternalLocation, on_delete=models.PROTECT, related_name='transfers_in')
    quantity = models.DecimalField(max_digits=16, decimal_places=3)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self.reference_id:
            self.reference_id = generate_reference_id('TRF', default_prefix='TRF', include_year=True, padding=5)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.reference_id}: {self.from_location.code} -> {self.to_location.code}"


class StockReservation(models.Model):
    STATUS_CHOICES = [
        ('ACTIVE', 'Active'),
        ('CONSUMED', 'Consumed'),
        ('RELEASED', 'Released'),
    ]

    stock = models.ForeignKey(Stock, on_delete=models.PROTECT, related_name='reservations')
    quantity = models.DecimalField(max_digits=16, decimal_places=3)
    reference_type = models.CharField(max_length=50, db_index=True)
    reference_id = models.CharField(max_length=100, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ACTIVE', db_index=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Reserve {self.quantity} ({self.reference_type}:{self.reference_id})"