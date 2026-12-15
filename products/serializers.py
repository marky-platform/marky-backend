from collections.abc import Mapping
import re

from rest_framework import serializers
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import URLValidator
from django.db import transaction, IntegrityError
from decimal import Decimal

from business.models import SocialMediaLink
from . import product_extras
from .models import (
    Product, ProductCategory, ProductVariant, ProductAddon, ProductMedia,
    Product3DModel, ProductCtaLabel, ProductCtaType,
)
from utils.uploads import file_extension, force_content_type, EXTENSION_TYPES
from .validators import (
    validate_media_extension, validate_media_size, validate_media_content, validate_video_codec,
    validate_glb_file, validate_usdz_file,
    validate_image_extension_only, validate_image_content,
)
from .promotions import (
    PROMOTION_TYPE_CONFLICT_MESSAGE,
    PROMOTION_WINDOW_ORDER_MESSAGE,
    promotion_type_conflict,
    promotion_window_is_invalid,
    resolve_effective_promotion,
    compute_promotion_status,
    ACTIVE as PROMOTION_ACTIVE,
)

# Currencies conventionally quoted without cents (mirrors ISO 4217 zero-decimal
# currencies relevant to Marky's markets, e.g. Guaraní Paraguayo).
ZERO_DECIMAL_CURRENCY_CODES = {'PYG'}


def format_currency_amount(amount, code):
    """Format a Decimal amount consistently for display, e.g. 'USD 1.000.000,00' or 'PYG 150.000'.

    Decimal places are currency-aware: zero-decimal currencies (see
    ZERO_DECIMAL_CURRENCY_CODES) are shown without cents, everything else
    with exactly 2. Thousands are dot-separated, decimals comma-separated
    (LATAM/Spanish formatting), matching how price inputs are normalized.
    """
    from decimal import Decimal, ROUND_HALF_UP

    if amount is None:
        return None

    if not isinstance(amount, Decimal):
        try:
            amount = Decimal(str(amount))
        except Exception:
            return None

    decimal_places = 0 if code in ZERO_DECIMAL_CURRENCY_CODES else 2
    quantum = Decimal('1') if decimal_places == 0 else Decimal('0.01')
    quantized = amount.quantize(quantum, rounding=ROUND_HALF_UP)

    if decimal_places == 0:
        integer_with_commas = f"{int(quantized):,}"
        integer_with_dots = integer_with_commas.replace(',', '.')
        return f"{code} {integer_with_dots}"

    s = f"{quantized:.2f}"
    integer_part, decimal_part = s.split('.')
    integer_with_commas = f"{int(integer_part):,}"  # '1,000,000'
    integer_with_dots = integer_with_commas.replace(',', '.')
    return f"{code} {integer_with_dots},{decimal_part}"


class ProductPriceMixin:
    """Provide helper methods used to compute/format primary/secondary prices.
    Field declarations (SerializerMethodField) must live on the concrete
    serializer classes so DRF will register them properly.
    """

    def _get_business_profile(self, obj):
        context_bp = self.context.get('business_profile')
        if context_bp is not None:
            return context_bp
        request = self.context.get('request')
        if request and hasattr(request.user, 'business_profile'):
            return request.user.business_profile
        # Try direct business attribute (Product)
        bp = getattr(obj, 'business', None)
        if bp:
            return bp

        # Fallback for related objects (ProductVariant, ProductAddon) which have a product
        product = getattr(obj, 'product', None)
        if product is not None:
            return getattr(product, 'business', None)

        return None

    def _format_currency_amount(self, amount, code):
        return format_currency_amount(amount, code)

    def _get_effective_discount_percentage(self, obj):
        """Return the effective Decimal discount percentage for a product,
        preferring the product's own discount when active, else the category's.
        Returns Decimal('0') when there is no currently-active discount, or
        when `obj` doesn't carry promo fields at all (e.g. ProductVariant/ProductAddon).
        """
        if not hasattr(obj, 'discount_percentage'):
            return Decimal('0')

        bundle = resolve_effective_promotion(obj)
        if bundle['status'] != PROMOTION_ACTIVE:
            return Decimal('0')
        return bundle['discount_percentage'] or Decimal('0')

    def _get_discounted_amounts(self, obj):
        """Return (discounted_primary, discounted_secondary, primary_currency, secondary_currency).

        If there is no active discount or currencies/amounts are missing, returns
        (None, None, None, None) or (None, None, primary_currency, secondary_currency)
        as appropriate.
        """
        bp = self._get_business_profile(obj)
        if not bp:
            return None, None, None, None

        primary_amount, secondary_amount, primary_currency, secondary_currency = obj.get_primary_secondary_amounts(bp)

        if primary_amount is None or primary_currency is None:
            return None, None, None, None

        percent = self._get_effective_discount_percentage(obj)
        if not percent or percent <= 0:
            return None, None, primary_currency, secondary_currency

        # Clamp percent between 0 and 100
        if percent < 0:
            percent = Decimal('0')
        if percent > Decimal('100'):
            percent = Decimal('100')

        factor = (Decimal('100') - percent) / Decimal('100')

        try:
            discounted_primary = primary_amount * factor
        except Exception:
            discounted_primary = None

        discounted_secondary = None
        if secondary_amount is not None:
            try:
                discounted_secondary = secondary_amount * factor
            except Exception:
                discounted_secondary = None

        return discounted_primary, discounted_secondary, primary_currency, secondary_currency

    def get_primary_price(self, obj):
        bp = self._get_business_profile(obj)
        if not bp:
            return None
        primary_amount, _, primary_currency, _ = obj.get_primary_secondary_amounts(bp)
        if primary_amount is None or primary_currency is None:
            return None
        return self._format_currency_amount(primary_amount, primary_currency.code)

    def get_primary_price_with_discount(self, obj):
        discounted_primary, _, primary_currency, _ = self._get_discounted_amounts(obj)
        if discounted_primary is None or primary_currency is None:
            return None
        return self._format_currency_amount(discounted_primary, primary_currency.code)

    def get_secondary_price(self, obj):
        bp = self._get_business_profile(obj)
        if not bp:
            return None
        _, secondary_amount, _, secondary_currency = obj.get_primary_secondary_amounts(bp)
        if secondary_amount is None or secondary_currency is None:
            return None
        return self._format_currency_amount(secondary_amount, secondary_currency.code)

    def get_secondary_price_with_discount(self, obj):
        _, discounted_secondary, _, secondary_currency = self._get_discounted_amounts(obj)
        if discounted_secondary is None or secondary_currency is None:
            return None
        return self._format_currency_amount(discounted_secondary, secondary_currency.code)


class ProductMediaSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductMedia
        fields = ['id', 'file', 'thumbnail', 'media_type', 'order']


# Límites de las listas anidadas de un producto (filas por request, incluidas
# las marcadas `_delete`). La galería final se limita aparte (3 imágenes, 1 video).
MAX_VARIANTS = 20
MAX_ADDONS = 20
MAX_MEDIA_ITEMS = 20
MAX_GALLERY_IMAGES = 3
MAX_GALLERY_VIDEOS = 1


def _media_type_for_file(file):
    """Tipo de media (image/video) derivado de la extensión ya validada del archivo."""
    content_type = EXTENSION_TYPES[file_extension(file)][1]
    return ProductMedia.VIDEO if content_type.startswith('video/') else ProductMedia.IMAGE


class ProductMediaInputSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    file = serializers.FileField(
        required=False,
        allow_null=True,
        validators=[validate_media_extension, validate_media_size, validate_media_content, validate_video_codec],
    )
    _delete = serializers.BooleanField(required=False, default=False)

    class Meta:
        model = ProductMedia
        fields = ['id', 'file', 'media_type', 'order', '_delete']

    def to_internal_value(self, data):
        if "_delete" in data and isinstance(data["_delete"], str):
            data["_delete"] = data["_delete"].lower() in ("true", "1")
        return super().to_internal_value(data)

    def validate(self, attrs):
        file = attrs.get('file')
        if file:
            # El tipo y el Content-Type guardados salen del archivo validado,
            # nunca de lo que declare el cliente.
            attrs['media_type'] = _media_type_for_file(file)
            force_content_type(file)
        else:
            attrs.pop('media_type', None)
            # Un elemento nuevo marcado `_delete` se ignora (create() lo omite): no exige archivo.
            if not attrs.get('id') and not attrs.get('_delete'):
                raise serializers.ValidationError({'file': 'El archivo es requerido para cada elemento nuevo de la galería.'})
        return attrs


class Product3DModelSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product3DModel
        fields = ['id', 'glb_file', 'usdz_file']


class Product3DModelInputSerializer(serializers.Serializer):
    # An empty file value (model_3d[usdz_file]=, as '' or None) means "not sent".
    glb_file = serializers.FileField(required=False, allow_null=True, validators=[validate_glb_file])
    usdz_file = serializers.FileField(required=False, allow_null=True, validators=[validate_usdz_file])
    remove_usdz = serializers.BooleanField(required=False, default=False)
    _delete = serializers.BooleanField(required=False, default=False)

    def to_internal_value(self, data):
        # A scalar model_3d (e.g. model_3d=abc) must be a 400, not a 500.
        if not isinstance(data, Mapping):
            raise serializers.ValidationError('Formato inválido para el modelo 3D.')
        data = {
            key: value for key, value in data.items()
            if not (key in ('glb_file', 'usdz_file') and value in ('', None))
        }
        return super().to_internal_value(data)


class DeletableNestedItemMixin:
    """Lets a nested child row be sent as a bare tombstone: {id, _delete: true}.

    Removing a variant/addon only needs its id, but the wrapped ModelSerializer
    otherwise requires `name`/`price` (they're non-blank on the model), which
    would reject a client that (reasonably) omits fields it isn't changing.
    Mirrors the string coercion ProductMediaInputSerializer.to_internal_value
    already does for `_delete`, since multipart delivers it as "true"/"1".
    """

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            flag = data.get('_delete')
            if isinstance(flag, str):
                flag = flag.strip().lower() in ('true', '1')
            item_id = data.get('id')
            if flag and item_id not in (None, ''):
                try:
                    return {'id': int(item_id), '_delete': True}
                except (TypeError, ValueError):
                    raise serializers.ValidationError({'id': 'Un número entero válido es requerido.'})
        return super().to_internal_value(data)


class ProductAddonSerializer(ProductPriceMixin, serializers.ModelSerializer):
    primary_price = serializers.SerializerMethodField()
    secondary_price = serializers.SerializerMethodField()

    class Meta:
        model = ProductAddon
        fields = '__all__'


class ProductAddonInputSerializer(DeletableNestedItemMixin, serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    _delete = serializers.BooleanField(required=False, default=False)

    class Meta:
        model = ProductAddon
        fields = ['id', 'name', 'price', '_delete']


class ProductVariantSerializer(ProductPriceMixin, serializers.ModelSerializer):
    primary_price = serializers.SerializerMethodField()
    secondary_price = serializers.SerializerMethodField()

    class Meta:
        model = ProductVariant
        fields = '__all__'


class ProductVariantInputSerializer(DeletableNestedItemMixin, serializers.ModelSerializer):
    image = serializers.ImageField(
        required=False,
        validators=[validate_image_extension_only, validate_media_size, validate_image_content],
    )
    id = serializers.IntegerField(required=False)
    _delete = serializers.BooleanField(required=False, default=False)

    class Meta:
        model = ProductVariant
        fields = ['id', 'name', 'price', 'description', 'image', '_delete']

    def validate(self, attrs):
        # A new variant (no `id`) must always carry an image. An existing
        # variant being updated doesn't have to resend it — the frontend
        # omits `image` from the payload when it's unchanged (already an
        # uploaded file on disk), and legacy variants saved before this rule
        # existed shouldn't be invalidated by an unrelated-field edit.
        #
        # No `_delete` exemption here: an id-less item is always a *create*
        # regardless of `_delete` (see ProductInputSerializer.create()/
        # process_related(), which only honor `_delete` for items that
        # already have an `id`) — so exempting `_delete` would let a payload
        # like `{"_delete": true}` with no id/image sail through validation
        # and still get created as an image-less variant.
        if not attrs.get('id') and not attrs.get('image'):
            raise serializers.ValidationError({
                'image': 'La imagen es requerida para cada presentación.'
            })
        return attrs


def validate_category_promotion_window(attrs, instance):
    """Inicio < fin para categorías, resuelto contra lo guardado en actualizaciones parciales."""
    if 'promotion_starts_at' not in attrs and 'promotion_ends_at' not in attrs:
        return
    starts_at = attrs.get('promotion_starts_at', getattr(instance, 'promotion_starts_at', None))
    ends_at = attrs.get('promotion_ends_at', getattr(instance, 'promotion_ends_at', None))
    if promotion_window_is_invalid(starts_at, ends_at):
        raise serializers.ValidationError({'promotion_ends_at': PROMOTION_WINDOW_ORDER_MESSAGE})


class ProductCategoryLiteSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductCategory
        fields = ['id', 'name']


class ProductCategoryBasicSerializer(serializers.ModelSerializer):
    promotion_status = serializers.SerializerMethodField()

    class Meta:
        model = ProductCategory
        fields = [
            'id', 'name', 'icon', 'multibuy_option', 'discount_percentage',
            'promotion_starts_at', 'promotion_ends_at', 'promotion_status', 'is_available'
        ]

    def get_promotion_status(self, obj):
        return compute_promotion_status(
            obj.multibuy_option, obj.discount_percentage,
            obj.promotion_starts_at, obj.promotion_ends_at,
        )

    def validate(self, attrs):
        validate_category_promotion_window(attrs, self.instance)
        # One promotion type per row. Only evaluated when this request touches
        # a type field, so an unrelated save of a legacy row still goes through.
        if 'multibuy_option' in attrs or 'discount_percentage' in attrs:
            multibuy_option = attrs.get('multibuy_option', getattr(self.instance, 'multibuy_option', None))
            discount_percentage = attrs.get('discount_percentage', getattr(self.instance, 'discount_percentage', None))
            if promotion_type_conflict(multibuy_option, discount_percentage):
                raise serializers.ValidationError({
                    'multibuy_option': PROMOTION_TYPE_CONFLICT_MESSAGE
                })
        return attrs


class ProductSerializer(ProductPriceMixin, serializers.ModelSerializer):
    public_path = serializers.CharField(read_only=True)
    primary_price = serializers.SerializerMethodField()
    secondary_price = serializers.SerializerMethodField()
    primary_price_with_discount = serializers.SerializerMethodField()
    secondary_price_with_discount = serializers.SerializerMethodField()
    variants = ProductVariantSerializer(many=True, read_only=True)
    addons = ProductAddonSerializer(many=True, read_only=True)
    media = ProductMediaSerializer(many=True, read_only=True)
    model_3d = Product3DModelSerializer(read_only=True, allow_null=True)
    category = ProductCategoryLiteSerializer(read_only=True)
    # Category promotion fields (read-only, sourced from related ProductCategory)
    category_multibuy_option = serializers.CharField(source='category.multibuy_option', read_only=True, allow_null=True)
    category_discount_percentage = serializers.DecimalField(source='category.discount_percentage', max_digits=5, decimal_places=2, read_only=True)
    category_promotion_starts_at = serializers.DateTimeField(source='category.promotion_starts_at', read_only=True, allow_null=True)
    category_promotion_ends_at = serializers.DateTimeField(source='category.promotion_ends_at', read_only=True, allow_null=True)
    # Status of the PRODUCT'S OWN promo config (not category-inherited): this
    # is the edit form for this product's row, so "Esta promoción ya
    # finalizó" must reflect what's actually stored on it, not an inherited
    # category promo (see category_promotion_status for that).
    promotion_status = serializers.SerializerMethodField()
    category_promotion_status = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            'id', 'name', 'public_code', 'public_path', 'description', 'price', 'category', 'is_active',
            'category_multibuy_option', 'category_discount_percentage', 'category_promotion_starts_at', 'category_promotion_ends_at',
            'category_promotion_status',
            'stopper', 'multibuy_option', 'discount_percentage', 'is_available',
            'promotion_starts_at', 'promotion_ends_at', 'promotion_status', 'business',
            'variants', 'addons', 'media', 'model_3d',
            'featured_ingredients', 'presentation', 'allergens', 'celiac_info',
            'cta_enabled', 'cta_type', 'cta_label', 'cta_destination',
            # Human-readable prices for the business context
            'primary_price', 'secondary_price',
            # Human-readable discounted prices
            'primary_price_with_discount', 'secondary_price_with_discount'
        ]

    def get_promotion_status(self, obj):
        return compute_promotion_status(
            obj.multibuy_option, obj.discount_percentage,
            obj.promotion_starts_at, obj.promotion_ends_at,
        )

    def get_category_promotion_status(self, obj):
        category = getattr(obj, 'category', None)
        if category is None:
            return None
        return compute_promotion_status(
            category.multibuy_option, category.discount_percentage,
            category.promotion_starts_at, category.promotion_ends_at,
        )


class ProductLiteSerializer(ProductPriceMixin, serializers.ModelSerializer):
    public_path = serializers.CharField(read_only=True)
    isFavorite = serializers.SerializerMethodField()
    isRecommended = serializers.SerializerMethodField()
    image = serializers.SerializerMethodField()
    image_thumbnail = serializers.SerializerMethodField()
    # Promotion fields: resolved (product-overrides-category, as one atomic
    # bundle) via resolve_effective_promotion — see _get_promotion_bundle.
    multibuy_option = serializers.SerializerMethodField()
    discount_percentage = serializers.SerializerMethodField()
    promotion_starts_at = serializers.SerializerMethodField()
    promotion_ends_at = serializers.SerializerMethodField()
    promotion_status = serializers.SerializerMethodField()
    primary_price = serializers.SerializerMethodField()
    secondary_price = serializers.SerializerMethodField()
    # Human-readable discounted prices (None when there is no active percentage discount)
    primary_price_with_discount = serializers.SerializerMethodField()
    secondary_price_with_discount = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = ['id', 'name', 'public_code', 'public_path', 'description', 'price', 'isFavorite', 'isRecommended', 'image', 'image_thumbnail',
                  'multibuy_option', 'discount_percentage', 'promotion_starts_at', 'promotion_ends_at',
                  'promotion_status', 'is_available',
                  'primary_price', 'secondary_price',
                  'primary_price_with_discount', 'secondary_price_with_discount']

    # _get_business_profile is inherited from ProductPriceMixin — for a
    # Product instance it resolves identically (context override, then
    # request.user's own profile, then obj.business), so overriding it here
    # too only risked the two copies drifting out of sync on a future fix
    # (the A2 context-priority patch already had to touch both).

    def _get_amounts(self, obj):
        """Memoized get_primary_secondary_amounts(bp) per object.

        This serializer is reused across every product in a list (ListSerializer
        calls the same child instance per item), and primary/secondary/discounted
        price fields each need this same tuple — cache it per-pk to avoid redoing
        the Decimal arithmetic and business-profile lookup once per field.
        """
        cache = self.context.setdefault('_amounts_cache', {})
        if obj.pk not in cache:
            bp = self._get_business_profile(obj)
            cache[obj.pk] = obj.get_primary_secondary_amounts(bp) if bp else (None, None, None, None)
        return cache[obj.pk]

    def get_primary_price(self, obj):
        primary_amount, _, primary_currency, _ = self._get_amounts(obj)
        if primary_amount is None or primary_currency is None:
            return None
        return self._format_currency_amount(primary_amount, primary_currency.code)

    def get_secondary_price(self, obj):
        _, secondary_amount, _, secondary_currency = self._get_amounts(obj)
        if secondary_amount is None or secondary_currency is None:
            return None
        return self._format_currency_amount(secondary_amount, secondary_currency.code)

    def _get_promotion_bundle(self, obj):
        """Memoized resolve_effective_promotion(obj) per-pk (see _get_amounts)."""
        cache = self.context.setdefault('_promotion_cache', {})
        if obj.pk not in cache:
            cache[obj.pk] = resolve_effective_promotion(obj)
        return cache[obj.pk]

    def _get_discounted_amounts(self, obj):
        primary_amount, secondary_amount, primary_currency, secondary_currency = self._get_amounts(obj)
        if primary_amount is None or primary_currency is None:
            return None, None, None, None

        bundle = self._get_promotion_bundle(obj)
        percent = bundle['discount_percentage'] if bundle['status'] == PROMOTION_ACTIVE else None
        if not percent or percent <= 0:
            return None, None, primary_currency, secondary_currency

        if percent < 0:
            percent = Decimal('0')
        if percent > Decimal('100'):
            percent = Decimal('100')

        factor = (Decimal('100') - percent) / Decimal('100')

        try:
            discounted_primary = primary_amount * factor
        except Exception:
            discounted_primary = None

        discounted_secondary = None
        if secondary_amount is not None:
            try:
                discounted_secondary = secondary_amount * factor
            except Exception:
                discounted_secondary = None

        return discounted_primary, discounted_secondary, primary_currency, secondary_currency

    def get_isFavorite(self, obj):
        return obj.stopper == 'FAVORITE'

    def get_isRecommended(self, obj):
        return obj.stopper == 'RECOMMENDED'

    def _media_url(self, file):
        request = self.context.get('request')
        return request.build_absolute_uri(file.url) if request else file.url

    def _first_image(self, obj):
        # Una sola consulta por producto para `image` e `image_thumbnail`.
        if not hasattr(obj, '_first_image_media'):
            # F-22: con `media` prefetcheado se filtra en Python (sin consultas extra); sin prefetch
            # una sola consulta LIMIT 1 evita cargar todas las filas (incl. videos) por producto.
            if 'media' in getattr(obj, '_prefetched_objects_cache', {}):
                obj._first_image_media = next(
                    (m for m in obj.media.all() if m.media_type == ProductMedia.IMAGE), None,
                )
            else:
                obj._first_image_media = obj.media.filter(media_type=ProductMedia.IMAGE).first()
        return obj._first_image_media

    def get_image(self, obj):
        media = self._first_image(obj)
        return self._media_url(media.file) if media else None

    def get_image_thumbnail(self, obj):
        # Miniatura de la misma imagen que `image`; None si aún no existe (el cliente usa `image`).
        media = self._first_image(obj)
        return self._media_url(media.thumbnail) if media and media.thumbnail else None

    def get_multibuy_option(self, obj):
        bundle = self._get_promotion_bundle(obj)
        return bundle['multibuy_option'] if bundle['status'] == PROMOTION_ACTIVE else None

    def get_discount_percentage(self, obj):
        bundle = self._get_promotion_bundle(obj)
        return bundle['discount_percentage'] if bundle['status'] == PROMOTION_ACTIVE else Decimal('0')

    def get_promotion_starts_at(self, obj):
        return self._get_promotion_bundle(obj)['promotion_starts_at']

    def get_promotion_ends_at(self, obj):
        return self._get_promotion_bundle(obj)['promotion_ends_at']

    def get_promotion_status(self, obj):
        return self._get_promotion_bundle(obj)['status']


class ProductCategoryWithProductsSerializer(serializers.ModelSerializer):
    products = ProductLiteSerializer(many=True, read_only=True)
    promotion_status = serializers.SerializerMethodField()

    class Meta:
        model = ProductCategory
        fields = [
            'id', 'name', 'icon', 'multibuy_option', 'discount_percentage',
            'promotion_starts_at', 'promotion_ends_at', 'promotion_status', 'is_available', 'products'
        ]

    def get_promotion_status(self, obj):
        return compute_promotion_status(
            obj.multibuy_option, obj.discount_percentage,
            obj.promotion_starts_at, obj.promotion_ends_at,
        )


class PromotionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductCategory
        fields = ['multibuy_option', 'discount_percentage', 'promotion_starts_at', 'promotion_ends_at']

    def validate(self, attrs):
        validate_category_promotion_window(attrs, self.instance)
        # Same rule as ProductInputSerializer: a promotion window with no
        # discount/multibuy type configured is a no-op, so reject it when
        # this request is the one setting the dates.
        promo_fields_touched = any(
            field in attrs
            for field in ('multibuy_option', 'discount_percentage', 'promotion_starts_at', 'promotion_ends_at')
        )
        if promo_fields_touched:
            multibuy_option = attrs.get('multibuy_option', getattr(self.instance, 'multibuy_option', None))
            discount_percentage = attrs.get('discount_percentage', getattr(self.instance, 'discount_percentage', None))
            starts_at = attrs.get('promotion_starts_at', getattr(self.instance, 'promotion_starts_at', None))
            ends_at = attrs.get('promotion_ends_at', getattr(self.instance, 'promotion_ends_at', None))
            has_type = bool(multibuy_option) or (discount_percentage is not None and discount_percentage > 0)
            # Only when this request touches a type field: a date-only edit of
            # a legacy row must still be able to go through.
            type_touched = 'multibuy_option' in attrs or 'discount_percentage' in attrs
            if type_touched and promotion_type_conflict(multibuy_option, discount_percentage):
                raise serializers.ValidationError({
                    'multibuy_option': PROMOTION_TYPE_CONFLICT_MESSAGE
                })
            has_dates = bool(starts_at) or bool(ends_at)
            if has_dates and not has_type:
                raise serializers.ValidationError({
                    'discount_percentage': 'Debes seleccionar Descuento u Oferta para activar la promoción.'
                })
        return attrs


class ProductCategoryOrderSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    order = serializers.IntegerField()


class ProductCategoryOrderUpdateSerializer(serializers.Serializer):
    categories = ProductCategoryOrderSerializer(many=True)


class ProductOrderUpdateSerializer(serializers.Serializer):
    product_ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=True)


class RawJSONField(serializers.JSONField):
    """JSONField that hands the raw multipart value to validate_<field>.

    DRF's default wraps HTML-form values in a JSONString (and would turn a
    normalized None into the string "None"); the validators in
    product_extras parse JSON strings themselves.
    """

    def get_value(self, dictionary):
        return dictionary.get(self.field_name, serializers.empty)


class ProductInputSerializer(serializers.ModelSerializer):
    variants = ProductVariantInputSerializer(many=True, required=False, max_length=MAX_VARIANTS)
    addons = ProductAddonInputSerializer(many=True, required=False, max_length=MAX_ADDONS)
    media = ProductMediaInputSerializer(many=True, required=False, max_length=MAX_MEDIA_ITEMS)
    model_3d = Product3DModelInputSerializer(required=False, allow_null=True)
    description = serializers.CharField(max_length=300)
    category = serializers.PrimaryKeyRelatedField(
        queryset=ProductCategory.objects.none(), required=False, allow_null=True
    )

    featured_ingredients = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    allergens = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    presentation = RawJSONField(required=False, allow_null=True)
    celiac_info = RawJSONField(required=False, allow_null=True)

    class Meta:
        model = Product
        fields = [
            'name', 'description', 'price', 'category', 'is_active',
            'stopper', 'multibuy_option', 'discount_percentage',
            'promotion_starts_at', 'promotion_ends_at',
            'variants', 'addons', 'media', 'model_3d', 'is_available',
            'featured_ingredients', 'presentation', 'allergens', 'celiac_info',
            'cta_enabled', 'cta_type', 'cta_label', 'cta_destination',
        ]
        # DRF >= 3.18 turns single-field *conditional* UniqueConstraints
        # (unique_*_stopper_per_category) into UniqueTogetherValidators that
        # force `category` to be required. It is optional here and the
        # favorite/recommended stopper conflict is checked in _stopper_conflict,
        # so keep the pre-3.18 behaviour of no auto-generated validators.
        validators = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get('request')
        if request is not None and hasattr(request.user, 'business_profile'):
            self.fields['category'].queryset = ProductCategory.objects.filter(
                business=request.user.business_profile
            )

    # Fields the caller never sent are left untouched by DRF's own partial
    # (PATCH) handling for free — that's what stops an unrelated-field save
    # from wiping promo config. What DRF does NOT handle for free is a
    # caller that explicitly wants to CLEAR a field: multipart/form-data (and
    # drf_nested_forms' own dict-swap for nested bracketed keys, see
    # promotions.py) means '' arrives as a literal string rather than being
    # converted to None the way a real JSON `null` would be. Normalize that
    # deterministically here rather than relying on DRF's HTML-form
    # empty-string convention, which only fires for genuine QueryDicts.
    _CLEARABLE_PROMOTION_FIELDS = (
        'multibuy_option', 'promotion_starts_at', 'promotion_ends_at',
        'presentation', 'celiac_info', 'model_3d',
    )
    # Free-text CSV fields: only "" clears ("null"/"none" may be a real value).
    _CLEARABLE_CSV_FIELDS = ('featured_ingredients', 'allergens')
    _CLEARABLE_CTA_FIELDS = ('cta_type', 'cta_label', 'cta_destination')

    def to_internal_value(self, data):
        data = data.copy()
        for field in self._CLEARABLE_PROMOTION_FIELDS:
            if field in data:
                raw = data.get(field)
                if isinstance(raw, str) and raw.strip().lower() in ('', 'null', 'none'):
                    data[field] = None
        for field in self._CLEARABLE_CSV_FIELDS:
            if field in data:
                raw = data.get(field)
                if isinstance(raw, str) and raw.strip() == '':
                    data[field] = None
                # drf_nested_forms (used when bracket keys such as media[0][id]
                # are in the same request) turns "true"/"false"/"123" into
                # bool/int; hand the CharField the original-looking text back.
                elif isinstance(raw, bool):
                    data[field] = 'true' if raw else 'false'
                elif isinstance(raw, int):
                    data[field] = str(raw)
        for field in self._CLEARABLE_CTA_FIELDS:
            if field in data:
                raw = data.get(field)
                if isinstance(raw, str) and raw.strip().lower() in ('', 'null', 'none'):
                    data[field] = None
        return super().to_internal_value(data)

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        # Re-query instead of reading the reverse accessor: it may be cached
        # from before _apply_model_3d created/deleted the row.
        model_3d = Product3DModel.objects.filter(product=instance).first()
        ret['model_3d'] = (
            Product3DModelSerializer(model_3d, context=self.context).data if model_3d else None
        )
        return ret

    def validate_featured_ingredients(self, value):
        return product_extras.normalize_featured_ingredients(value)

    def validate_allergens(self, value):
        return product_extras.normalize_allergens(value)

    def validate_presentation(self, value):
        return product_extras.validate_presentation(value)

    def validate_celiac_info(self, value):
        return product_extras.validate_celiac_info(value)

    STOPPER_CONFLICT_LABELS = {
        'FAVORITE': 'Favorito del mes',
        'RECOMMENDED': 'Recomendado',
    }

    STOPPER_CONFLICT_MESSAGES = {
        'FAVORITE': (
            'Esta categoría ya tiene un Favorito del mes. Para mover este producto, '
            'primero quita esa etiqueta o cambia el favorito actual.'
        ),
        'RECOMMENDED': (
            'Esta categoría ya tiene un Recomendado. Para mover este producto, '
            'primero quita esa etiqueta o cambia el recomendado actual.'
        ),
    }

    def _stopper_conflict(self, stopper, category, exclude_pk=None):
        """Return the Product already holding `stopper` in `category`, or None.

        Shared by the proactive validate() check and the IntegrityError
        backstops in create()/update(): after a race loses to the DB
        constraint, re-querying (rather than trusting the caller's stopper
        value alone) confirms it really was a stopper conflict — not some
        unrelated IntegrityError — without relying on parsing the driver's
        error message, which differs between Postgres and SQLite.
        """
        label = self.STOPPER_CONFLICT_LABELS.get(stopper)
        if label is None or category is None:
            return None
        conflicting = Product.objects.filter(category=category, stopper=stopper)
        if exclude_pk is not None:
            conflicting = conflicting.exclude(pk=exclude_pk)
        return conflicting.first()

    def validate(self, attrs):
        stopper = attrs.get('stopper', getattr(self.instance, 'stopper', None))
        category = attrs.get('category', getattr(self.instance, 'category', None))

        existing = self._stopper_conflict(
            stopper, category, exclude_pk=self.instance.pk if self.instance is not None else None
        )
        if existing is not None:
            raise serializers.ValidationError({
                'error': self.STOPPER_CONFLICT_MESSAGES[stopper]
            })

        cta_fields = ('cta_enabled', 'cta_type', 'cta_label', 'cta_destination')
        if any(field in attrs for field in cta_fields):
            enabled = attrs.get(
                'cta_enabled', getattr(self.instance, 'cta_enabled', False)
            )
            if not enabled:
                attrs.update({
                    'cta_enabled': False,
                    'cta_type': None,
                    'cta_label': None,
                    'cta_destination': None,
                })
            else:
                cta_type = attrs.get(
                    'cta_type', getattr(self.instance, 'cta_type', None)
                )
                cta_label = attrs.get(
                    'cta_label', getattr(self.instance, 'cta_label', None)
                )
                destination = attrs.get(
                    'cta_destination', getattr(self.instance, 'cta_destination', None)
                )

                field_errors = {}
                if not cta_type:
                    field_errors['cta_type'] = 'Selecciona WhatsApp o Enlace externo.'
                if not cta_label:
                    field_errors['cta_label'] = 'Selecciona el texto del botón.'
                if not destination:
                    field_errors['cta_destination'] = 'Selecciona o ingresa un destino.'
                if field_errors:
                    raise serializers.ValidationError(field_errors)

                allowed_labels = {
                    ProductCtaType.WHATSAPP: {
                        ProductCtaLabel.ORDER_WHATSAPP,
                        ProductCtaLabel.INTERESTED,
                        ProductCtaLabel.MORE_INFO,
                    },
                    ProductCtaType.EXTERNAL_LINK: {
                        ProductCtaLabel.INTERESTED,
                        ProductCtaLabel.MORE_INFO,
                        ProductCtaLabel.BUY_NOW,
                    },
                }
                if cta_label not in allowed_labels.get(cta_type, set()):
                    raise serializers.ValidationError({
                        'cta_label': 'El texto seleccionado no corresponde al tipo de CTA.'
                    })

                destination = str(destination).strip()
                if cta_type == ProductCtaType.WHATSAPP:
                    destination = re.sub(r'\D', '', destination)
                    request = self.context.get('request')
                    business = (
                        request.user.business_profile
                        if request is not None and hasattr(request.user, 'business_profile')
                        else getattr(self.instance, 'business', None)
                    )
                    if (
                        business is None
                        or not SocialMediaLink.objects.filter(
                            business=business,
                            platform='whatsapp',
                            url=destination,
                        ).exists()
                    ):
                        raise serializers.ValidationError({
                            'cta_destination': 'Selecciona un número de WhatsApp configurado en tu negocio.'
                        })
                elif cta_type == ProductCtaType.EXTERNAL_LINK:
                    validator = URLValidator(schemes=['http', 'https'])
                    try:
                        validator(destination)
                    except DjangoValidationError:
                        raise serializers.ValidationError({
                            'cta_destination': 'Ingresa una URL válida que comience con http:// o https://.'
                        })
                else:
                    raise serializers.ValidationError({
                        'cta_type': 'Selecciona WhatsApp o Enlace externo.'
                    })
                attrs['cta_destination'] = destination

        # Resolve against self.instance so a partial update that only sends
        # one of the two dates is still checked against the other's stored
        # value. Deliberately no "end must be in the future" rule — an
        # already-expired promotion must survive an unrelated-field save
        # (see products/promotions.py), so past end dates are valid.
        starts_at = attrs.get('promotion_starts_at', getattr(self.instance, 'promotion_starts_at', None))
        ends_at = attrs.get('promotion_ends_at', getattr(self.instance, 'promotion_ends_at', None))
        if promotion_window_is_invalid(starts_at, ends_at):
            raise serializers.ValidationError({
                'promotion_ends_at': PROMOTION_WINDOW_ORDER_MESSAGE
            })

        # A promotion window (dates) with no actual discount/multibuy type is
        # a no-op that misleads the merchant into thinking a promo is live.
        # Only checked when this request actually touches a promo field —
        # an unrelated-field save (e.g. price) must still be able to go
        # through untouched even for a legacy product saved before this rule
        # existed.
        promo_fields_touched = any(
            field in attrs
            for field in ('multibuy_option', 'discount_percentage', 'promotion_starts_at', 'promotion_ends_at')
        )
        if promo_fields_touched:
            multibuy_option = attrs.get('multibuy_option', getattr(self.instance, 'multibuy_option', None))
            discount_percentage = attrs.get('discount_percentage', getattr(self.instance, 'discount_percentage', None))
            has_type = bool(multibuy_option) or (discount_percentage is not None and discount_percentage > 0)
            # Only when this request touches a type field: a date-only edit of
            # a legacy row must still be able to go through.
            type_touched = 'multibuy_option' in attrs or 'discount_percentage' in attrs
            if type_touched and promotion_type_conflict(multibuy_option, discount_percentage):
                raise serializers.ValidationError({
                    'multibuy_option': PROMOTION_TYPE_CONFLICT_MESSAGE
                })
            has_dates = bool(starts_at) or bool(ends_at)
            if has_dates and not has_type:
                raise serializers.ValidationError({
                    'discount_percentage': 'Debes seleccionar Descuento u Oferta para activar la promoción.'
                })

        # A USDZ is only an add-on to a GLB: it can't start a model on its own.
        model_3d_data = attrs.get('model_3d')
        if (
            model_3d_data
            and model_3d_data.get('_delete')
            and (model_3d_data.get('glb_file') or model_3d_data.get('usdz_file'))
        ):
            raise serializers.ValidationError({
                'model_3d': ['No se puede eliminar el modelo 3D y subir archivos a la vez.']
            })
        if (
            model_3d_data
            and not model_3d_data.get('_delete')
            and model_3d_data.get('usdz_file')
            and not model_3d_data.get('glb_file')
        ):
            has_model = (
                self.instance is not None
                and Product3DModel.objects.filter(product=self.instance).exists()
            )
            if not has_model:
                raise serializers.ValidationError({
                    'model_3d': {
                        'glb_file': ['Para agregar el archivo USDZ primero sube el archivo GLB.']
                    }
                })

        # media is the full desired gallery state (existing items kept/updated,
        # new items, and items flagged `_delete`); when omitted entirely
        # (e.g. a PATCH that doesn't touch the gallery) there's nothing to
        # check. Images and videos cap independently.
        media_data = attrs.get('media')
        if media_data is not None:
            # La cuota se calcula sobre el estado final: las filas existentes que
            # el payload no menciona se conservan (process_related no las borra),
            # así que cuentan igual que las nuevas.
            final_types = {}
            if self.instance is not None:
                final_types = {m.id: m.media_type for m in self.instance.media.all()}
            new_types = []
            for item in media_data:
                item_id = item.get('id')
                if item_id:
                    if item_id not in final_types:
                        continue  # id ajeno/inexistente: process_related lo ignora
                    if item.get('_delete'):
                        del final_types[item_id]
                    elif item.get('media_type'):
                        final_types[item_id] = item['media_type']
                elif not item.get('_delete'):
                    new_types.append(item.get('media_type', ProductMedia.IMAGE))
            all_types = list(final_types.values()) + new_types
            if all_types.count(ProductMedia.IMAGE) > MAX_GALLERY_IMAGES:
                raise serializers.ValidationError({
                    'media': f'No se pueden tener más de {MAX_GALLERY_IMAGES} imágenes en la galería.'
                })
            if all_types.count(ProductMedia.VIDEO) > MAX_GALLERY_VIDEOS:
                raise serializers.ValidationError({
                    'media': f'No se puede tener más de {MAX_GALLERY_VIDEOS} video en la galería.'
                })

        return attrs

    @transaction.atomic
    def create(self, validated_data):
        variants_data = validated_data.pop('variants', [])
        addons_data = validated_data.pop('addons', [])
        media_data = validated_data.pop('media', [])
        model_3d_data = validated_data.pop('model_3d', None)

        try:
            # Nested atomic = savepoint: on IntegrityError, only this insert
            # rolls back, leaving the outer transaction usable so the
            # conflict re-check below can still query the DB.
            with transaction.atomic():
                product = Product.objects.create(**validated_data)
        except IntegrityError:
            stopper = validated_data.get('stopper')
            category = validated_data.get('category')
            label = self.STOPPER_CONFLICT_LABELS.get(stopper)
            if label is not None and self._stopper_conflict(stopper, category) is not None:
                raise serializers.ValidationError({
                    'error': self.STOPPER_CONFLICT_MESSAGES[stopper]
                })
            raise

        for variant_data in variants_data:
            if '_delete' in variant_data:
                variant_data.pop('_delete')
            ProductVariant.objects.create(product=product, **variant_data)

        for addon_data in addons_data:
            if '_delete' in addon_data:
                addon_data.pop('_delete')
            ProductAddon.objects.create(product=product, **addon_data)

        for media_item in media_data:
            if media_item.get('_delete'):
                continue  # en create no hay nada que borrar
            media_item = {k: v for k, v in media_item.items() if k not in ('id', '_delete')}
            ProductMedia.objects.create(product=product, **media_item)

        self._apply_model_3d(product, model_3d_data)

        return product

    @staticmethod
    def _apply_model_3d(product, data):
        """Create/replace/clear/delete the product's 3D model from `model_3d`.

        Omitted (None) leaves the stored model untouched. Replaced or cleared
        files are removed from storage once the transaction commits.
        """
        if not data:
            return
        # Lock the product row so concurrent saves (double submit, two tabs)
        # serialize here instead of racing on the OneToOne insert/replace.
        Product.objects.select_for_update().filter(pk=product.pk).exists()
        model = Product3DModel.objects.filter(product=product).first()

        if data.get('_delete'):
            if model is not None:
                model.delete()  # post_delete signal removes the stored files
            return

        glb_file = data.get('glb_file')
        usdz_file = data.get('usdz_file')
        remove_usdz = data.get('remove_usdz')
        if not (glb_file or usdz_file or remove_usdz):
            return

        if glb_file:
            glb_file.content_type = 'model/gltf-binary'
        if usdz_file:
            usdz_file.content_type = 'model/vnd.usdz+zip'

        if model is None:
            if not glb_file:
                return  # validate() rejects a USDZ without a GLB; nothing to clear
            model = Product3DModel(product=product)
        # Los archivos reemplazados o quitados los borra storage_cleanup tras el commit.

        if glb_file:
            model.glb_file = glb_file
        if usdz_file:
            model.usdz_file = usdz_file
        elif remove_usdz:
            model.usdz_file = None
        model.save()

    @transaction.atomic
    def update(self, instance, validated_data):
        variants_data = validated_data.pop('variants', [])
        addons_data = validated_data.pop('addons', [])
        media_data = validated_data.pop('media', [])
        model_3d_data = validated_data.pop('model_3d', None)

        try:
            with transaction.atomic():
                instance = super().update(instance, validated_data)
        except IntegrityError:
            stopper = validated_data.get('stopper', instance.stopper)
            category = validated_data.get('category', instance.category)
            label = self.STOPPER_CONFLICT_LABELS.get(stopper)
            if label is not None and self._stopper_conflict(stopper, category, exclude_pk=instance.pk) is not None:
                raise serializers.ValidationError({
                    'error': self.STOPPER_CONFLICT_MESSAGES[stopper]
                })
            raise

        # Helper to process related objects generically
        def process_related(model_class, existing_qs, items_data, create_fields_map=None):
            """
            model_class: ProductVariant, ProductMedia, etc.
            existing_qs: instance.variants.all()
            items_data: list of dicts from validated_data (or None)
            create_fields_map: optional function to map incoming dict -> create kwargs
            """
            if items_data is None:
                # If frontend didn't send anything for this relation, do nothing
                return

            keep_ids = []
            for item in items_data:
                item_id = item.get('id', None)
                should_delete = item.get('_delete', False)

                if item_id:
                    # Existing object: fetch and update or delete
                    try:
                        obj = existing_qs.get(id=item_id)
                    except model_class.DoesNotExist:
                        continue

                    if should_delete:
                        obj.delete()
                        continue

                    # Update allowed fields — avoid overwriting file field with None
                    update_data = {k: v for k, v in item.items() if k not in ('id', '_delete')}

                    # If file/image present, assign it
                    for k, v in update_data.items():
                        if v is not None:
                            setattr(obj, k, v)
                    obj.save()
                    keep_ids.append(obj.id)
                else:
                    # New item (no id): create
                    create_kwargs = {k: v for k, v in item.items() if k != '_delete'}
                    create_kwargs['product'] = instance
                    new_obj = model_class.objects.create(**create_kwargs)
                    keep_ids.append(new_obj.id)

            # Optionally: If you want strict behavior to remove any existing objects not in keep_ids:
            # existing_qs.exclude(id__in=keep_ids).delete()

        # Process each relation
        process_related(ProductVariant, instance.variants, variants_data)
        process_related(ProductAddon, instance.addons, addons_data)
        process_related(ProductMedia, instance.media, media_data)
        self._apply_model_3d(instance, model_3d_data)

        return instance

