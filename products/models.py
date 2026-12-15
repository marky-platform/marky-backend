from decimal import Decimal
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import IntegrityError, models, router, transaction
from business.models import BusinessProfile
from utils.thumbnails import make_thumbnail
from .public_codes import MAX_CODE_ATTEMPTS, build_public_path, generate_public_code

DISCOUNT_PERCENTAGE_VALIDATORS = [MinValueValidator(Decimal('0')), MaxValueValidator(Decimal('100'))]


class MultiBuyType(models.TextChoices):
    TWO_FOR_ONE = "2x1", "2x1"
    THREE_FOR_TWO = "3x2", "3x2"


class ProductCtaType(models.TextChoices):
    WHATSAPP = "whatsapp", "WhatsApp"
    EXTERNAL_LINK = "external_link", "Enlace externo"


class ProductCtaLabel(models.TextChoices):
    ORDER_WHATSAPP = "order_whatsapp", "Pedir en WhatsApp"
    INTERESTED = "interested", "Me interesa"
    MORE_INFO = "more_info", "Más información"
    BUY_NOW = "buy_now", "Comprar ahora"


class ProductCategory(models.Model):
    business = models.ForeignKey(BusinessProfile, on_delete=models.CASCADE, related_name='product_categories')
    name = models.CharField(max_length=255)
    icon = models.CharField(max_length=50)
    order = models.IntegerField(default=1)
    # promotion
    multibuy_option = models.CharField(
        max_length=10,
        choices=MultiBuyType.choices,
        null=True,
        blank=True,
        help_text="Oferta tipo 2x1, 3x2, etc."
    )
    discount_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=0, validators=DISCOUNT_PERCENTAGE_VALIDATORS
    )
    promotion_starts_at = models.DateTimeField(null=True, blank=True)
    promotion_ends_at = models.DateTimeField(null=True, blank=True)
    is_available = models.BooleanField(default=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Product Category"
        verbose_name_plural = "Product Categories"
        ordering = ['order', 'id']


def next_product_order(category):
    """Position that puts a product at the end of `category` (1 for an empty or missing one)."""
    if category is None:
        return 1
    max_order = Product.objects.filter(category=category).aggregate(models.Max('order'))['order__max']
    return (max_order or 0) + 1


class Product(models.Model):
    STOPPER_CHOICES = [
        ('FAVORITE', 'Favorito del mes'),
        ('RECOMMENDED', 'Recomendado'),
    ]

    name = models.CharField(max_length=255)
    # Stable public identifier used in `/<business>/<name>-<code>`; allocated on
    # create, immutable afterwards (see products/public_codes.py). The readable
    # prefix is derived from `name` on the fly and is never stored.
    public_code = models.CharField(
        max_length=6, editable=False, unique=True, default=generate_public_code,
    )
    description = models.TextField()
    price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0'))])
    category = models.ForeignKey(ProductCategory, on_delete=models.CASCADE,
                                 related_name='products', null=True, blank=True)
    is_active = models.BooleanField(default=True) ## hidden or visible
    is_available = models.BooleanField(default=True)
    stopper = models.CharField(
        max_length=20,
        choices=STOPPER_CHOICES,
        null=True,
        blank=True,
        help_text="Tipo de stopper activo (opcional)"
    )
    # promotion
    multibuy_option = models.CharField(
        max_length=10,
        choices=MultiBuyType.choices,
        null=True,
        blank=True,
        help_text="Oferta tipo 2x1, 3x2, etc."
    )
    discount_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=0, validators=DISCOUNT_PERCENTAGE_VALIDATORS
    )
    promotion_starts_at = models.DateTimeField(null=True, blank=True)
    promotion_ends_at = models.DateTimeField(null=True, blank=True)
    # optional informational metadata
    featured_ingredients = models.TextField(
        null=True, blank=True, help_text="Ingredientes destacados separados por coma (máx. 8)"
    )
    presentation = models.JSONField(
        null=True, blank=True, help_text="Presentación: cantidad, dimensiones y rendimiento (versionado)"
    )
    allergens = models.TextField(
        null=True, blank=True, help_text="Identificadores de alérgenos separados por coma"
    )
    celiac_info = models.JSONField(
        null=True, blank=True, help_text="Declaraciones SIN TACC; null = desactivado"
    )
    cta_enabled = models.BooleanField(default=False)
    cta_type = models.CharField(
        max_length=20, choices=ProductCtaType.choices, null=True, blank=True
    )
    cta_label = models.CharField(
        max_length=20, choices=ProductCtaLabel.choices, null=True, blank=True
    )
    cta_destination = models.CharField(max_length=2048, null=True, blank=True)
    # manual position inside its category (see products.catalog.product_display_ordering)
    order = models.PositiveIntegerField(default=0)
    #
    business = models.ForeignKey(BusinessProfile, on_delete=models.CASCADE, related_name='products')

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['category'],
                condition=models.Q(stopper='FAVORITE'),
                name='unique_favorite_stopper_per_category',
            ),
            models.UniqueConstraint(
                fields=['category'],
                condition=models.Q(stopper='RECOMMENDED'),
                name='unique_recommended_stopper_per_category',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        cta_enabled=False,
                        cta_type__isnull=True,
                        cta_label__isnull=True,
                        cta_destination__isnull=True,
                    )
                    | models.Q(
                        cta_enabled=True,
                        cta_type__isnull=False,
                        cta_label__isnull=False,
                        cta_destination__isnull=False,
                    )
                ),
                name='product_cta_complete_or_disabled',
            ),
        ]

    def __str__(self):
        return self.name

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._loaded_public_code = instance.__dict__.get('public_code')
        return instance

    def refresh_from_db(self, using=None, fields=None, **kwargs):
        # Django lazy-loads a deferred field through here: record the stored
        # code so a later save() compares against what the database holds.
        fields = None if fields is None else list(fields)
        super().refresh_from_db(using=using, fields=fields, **kwargs)
        if fields is None or 'public_code' in fields:
            self._loaded_public_code = self.__dict__.get('public_code')

    @property
    def public_path(self):
        """Canonical last URL segment `<readable-name>-<code>`; None without a code."""
        return build_public_path(self.name, self.public_code)

    def save(self, *args, **kwargs):
        if self._state.adding:
            self._save_with_new_public_code(*args, **kwargs)
            return
        if 'public_code' in self.__dict__ and self.public_code != self._stored_public_code(kwargs.get('using')):
            raise ValueError('Product.public_code is immutable.')
        super().save(*args, **kwargs)

    def _stored_public_code(self, using=None):
        """The code the database holds: remembered when loaded, else one query (deferred instances)."""
        loaded = getattr(self, '_loaded_public_code', None)
        if loaded is not None:
            return loaded
        return (
            type(self)._base_manager.using(using or router.db_for_write(type(self), instance=self))
            .filter(pk=self.pk).values_list('public_code', flat=True).first()
        )

    def _save_with_new_public_code(self, *args, **kwargs):
        """Insert; if a concurrent insert took the same code, retry with another."""
        using = kwargs.get('using') or router.db_for_write(type(self), instance=self)
        original_pk = self.pk  # explicit ids (restores/imports) must survive a retry
        for attempt in range(1, MAX_CODE_ATTEMPTS + 1):
            try:
                # Savepoint: a failed INSERT must not poison an enclosing transaction.
                with transaction.atomic(using=using):
                    super().save(*args, **kwargs)
            except IntegrityError:
                # The savepoint rolled the insert back; forget an id the DB assigned.
                self.pk = original_pk
                self._state.adding = True
                collided = Product.objects.filter(public_code=self.public_code).exists()
                if attempt == MAX_CODE_ATTEMPTS or not collided:
                    raise
                self.public_code = generate_public_code()
                continue
            self._loaded_public_code = self.public_code
            return

    def has_stopper(self):
        return self.stopper is not None

    def get_primary_secondary_amounts(self, business_profile=None):
        """Return (primary_amount, secondary_amount, primary_currency, secondary_currency).

        - All amounts are Decimal instances (or None where not applicable).
        - If secondary cannot be computed (missing currency or rate), secondary_amount will be None.
        """
        from decimal import Decimal

        bp = business_profile or self.business
        if not bp or not getattr(bp, 'primary_currency', None):
            return None, None, None, None

        price = self.price if self.price is not None else Decimal('0')
        primary_amount = price
        secondary_amount = None

        sec_currency = getattr(bp, 'secondary_currency', None)
        rate = getattr(bp, 'exchange_rate', None)
        is_p2s = getattr(bp, 'is_primary_to_secondary', True)

        if sec_currency and rate is not None:
            try:
                # rate and price are Decimals (model fields), arithmetic kept in Decimal
                if is_p2s:
                    secondary_amount = price * rate
                else:
                    # interpret rate as "1 secondary = rate primary" => 1 primary = 1/r secondary
                    if rate == 0:
                        secondary_amount = None
                    else:
                        secondary_amount = price / rate
            except Exception:
                secondary_amount = None

        return primary_amount, secondary_amount, bp.primary_currency, sec_currency


def refresh_thumbnail(instance, source_field, thumb_field='thumbnail', is_image=True):
    """Regenera la miniatura si `source_field` es una subida nueva (F-24).

    Sin archivo nuevo no hace nada, salvo limpiar la miniatura cuando el origen
    quedó vacío o ya no es una imagen. Si la miniatura falla queda vacía (nunca
    una miniatura vieja de otra imagen); el archivo anterior lo borra la limpieza F-18.
    """
    source = getattr(instance, source_field)
    if not source or not is_image:
        # Origen vacío o no imagen: no debe quedar una miniatura obsoleta.
        if getattr(instance, thumb_field):
            setattr(instance, thumb_field, None)
        return
    if getattr(source, '_committed', True):
        return
    thumb = make_thumbnail(source.file)
    if thumb is not None:
        getattr(instance, thumb_field).save(thumb.name, thumb, save=False)
    else:
        setattr(instance, thumb_field, None)


def _with_thumbnail_field(kwargs, source_field):
    """Si `update_fields` incluye el origen, incluye también 'thumbnail' para persistirla."""
    update_fields = kwargs.get('update_fields')
    if update_fields is not None and source_field in update_fields and 'thumbnail' not in update_fields:
        kwargs['update_fields'] = [*update_fields, 'thumbnail']
    return kwargs


class ProductVariant(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='variants')
    name = models.CharField(max_length=255)
    price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0'))])
    description = models.TextField(blank=True, null=True)
    image = models.ImageField(upload_to='product_variants/', blank=True, null=True)
    thumbnail = models.FileField(upload_to='product_thumbnails/', blank=True, null=True, editable=False)

    def save(self, *args, **kwargs):
        refresh_thumbnail(self, 'image')
        super().save(*args, **_with_thumbnail_field(kwargs, 'image'))

    def get_primary_secondary_amounts(self, business_profile=None):
        """Return (primary_amount, secondary_amount, primary_currency, secondary_currency)

        Mirrors Product.get_primary_secondary_amounts but uses the variant's own price
        and derives the business profile from the parent product if not provided.
        """
        from decimal import Decimal

        bp = business_profile or getattr(self.product, 'business', None)
        if not bp or not getattr(bp, 'primary_currency', None):
            return None, None, None, None

        price = self.price if self.price is not None else Decimal('0')
        primary_amount = price
        secondary_amount = None

        sec_currency = getattr(bp, 'secondary_currency', None)
        rate = getattr(bp, 'exchange_rate', None)
        is_p2s = getattr(bp, 'is_primary_to_secondary', True)

        if sec_currency and rate is not None:
            try:
                if is_p2s:
                    secondary_amount = price * rate
                else:
                    if rate == 0:
                        secondary_amount = None
                    else:
                        secondary_amount = price / rate
            except Exception:
                secondary_amount = None

        return primary_amount, secondary_amount, bp.primary_currency, sec_currency

    def __str__(self):
        return f'{self.product.name} - {self.name}'


class ProductAddon(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='addons')
    name = models.CharField(max_length=255)
    price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0'))])

    def __str__(self):
        return f'{self.product.name} - {self.name}'

    def get_primary_secondary_amounts(self, business_profile=None):
        """Return (primary_amount, secondary_amount, primary_currency, secondary_currency)

        Mirrors Product.get_primary_secondary_amounts but uses the addon's own price
        and derives the business profile from the parent product if not provided.
        """
        from decimal import Decimal

        bp = business_profile or getattr(self.product, 'business', None)
        if not bp or not getattr(bp, 'primary_currency', None):
            return None, None, None, None

        price = self.price if self.price is not None else Decimal('0')
        primary_amount = price
        secondary_amount = None

        sec_currency = getattr(bp, 'secondary_currency', None)
        rate = getattr(bp, 'exchange_rate', None)
        is_p2s = getattr(bp, 'is_primary_to_secondary', True)

        if sec_currency and rate is not None:
            try:
                if is_p2s:
                    secondary_amount = price * rate
                else:
                    if rate == 0:
                        secondary_amount = None
                    else:
                        secondary_amount = price / rate
            except Exception:
                secondary_amount = None

        return primary_amount, secondary_amount, bp.primary_currency, sec_currency


class ProductMedia(models.Model):
    IMAGE = 'image'
    VIDEO = 'video'

    MEDIA_TYPE_CHOICES = [
        (IMAGE, 'Image'),
        (VIDEO, 'Video'),
    ]

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='media')
    file = models.FileField(upload_to='product_media/')
    thumbnail = models.FileField(upload_to='product_thumbnails/', blank=True, null=True, editable=False)
    media_type = models.CharField(max_length=10, choices=MEDIA_TYPE_CHOICES, default=IMAGE)
    order = models.IntegerField(null=True, blank=True)

    def save(self, *args, **kwargs):
        refresh_thumbnail(self, 'file', is_image=self.media_type == self.IMAGE)
        super().save(*args, **_with_thumbnail_field(kwargs, 'file'))

    def __str__(self):
        return f'{self.product.name} - {self.media_type}'

    class Meta:
        ordering = ['media_type', 'order']


class Product3DModel(models.Model):
    product = models.OneToOneField(Product, on_delete=models.CASCADE, related_name='model_3d')
    glb_file = models.FileField(upload_to='product_3d/')
    usdz_file = models.FileField(upload_to='product_3d/', null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.product.name} - 3D'
