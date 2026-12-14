import re
from collections import defaultdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q, Sum
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import TruncDate
from django.utils import timezone

from products.models import Product, ProductMedia

from .models import AnalyticsEvent, CatalogVisitWindow

EventType = AnalyticsEvent.EventType

# Detección básica y testeable de automatizaciones evidentes. No pretende ser perfecta.
_BOT_UA_RE = re.compile(
    # `bot` solo como token propio: evita falsos positivos como el teléfono CUBOT o "Robot".
    r'(?<![a-z])bot\b|bot/|crawl|spider|slurp|headless|phantomjs|puppeteer|playwright|selenium|lighthouse|'
    r'pingdom|uptime|curl/|wget/|python-requests|python-urllib|httpclient|okhttp|'
    r'go-http-client|java/|libwww|scrapy|facebookexternalhit|whatsapp/|telegrambot',
    re.IGNORECASE,
)


def is_bot_user_agent(user_agent):
    """True si el User-Agent corresponde a un bot/cliente automatizado conocido.

    Un UA vacío no se considera bot (conservador). El valor crudo nunca se guarda.
    """
    if not user_agent:
        return False
    return bool(_BOT_UA_RE.search(user_agent))


# Ventana fija de deduplicación de visitas al catálogo, por (negocio, visitante anónimo).
CATALOG_VISIT_WINDOW = timedelta(hours=4)


def normalize_source(value):
    """Origen de una visita: `qr` y `ar_qr` solo si vienen explícitos; lo demás es Link.

    Navegación directa, favoritos, valores vacíos, desconocidos o de clientes viejos
    (`direct`/`other`) cuentan como `public_link`, así Link + QR siempre suma el total
    de visitas (`ar_qr` queda fuera de ambos y del total).
    """
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in (AnalyticsEvent.Source.QR, AnalyticsEvent.Source.AR_QR):
            return AnalyticsEvent.Source(cleaned)
    return AnalyticsEvent.Source.PUBLIC_LINK


def _claim_visit(business, visitor_id, now):
    """True si esta `catalog_visit` abre una visita nueva y debe contarse.

    Debe llamarse dentro de una transacción. La fila de ventana se bloquea con
    `select_for_update`, de modo que requests concurrentes del mismo visitante se
    serializan: solo uno encuentra la ventana vencida. Una visita ignorada no toca
    `last_counted_at`, así que los recargos no extienden la ventana. Usa la hora del
    servidor, nunca la del cliente.
    """
    windows = CatalogVisitWindow.objects.select_for_update()
    try:
        window = windows.get(business=business, visitor_id=visitor_id)
    except CatalogVisitWindow.DoesNotExist:
        try:
            with transaction.atomic():
                CatalogVisitWindow.objects.create(business=business, visitor_id=visitor_id, last_counted_at=now)
            return True
        except IntegrityError:
            # Otro request creó la fila entre el get y el create: reevaluar con bloqueo.
            window = windows.get(business=business, visitor_id=visitor_id)
    if now < window.last_counted_at + CATALOG_VISIT_WINDOW:
        return False
    window.last_counted_at = now
    window.save(update_fields=['last_counted_at'])
    return True


# ---------------------------------------------------------------- ingesta

def ingest_events(business, validated_events):
    """Inserta eventos ya validados de forma idempotente.

    Devuelve `(accepted, duplicates, rejected)`. Cada fila se inserta en su propio
    savepoint: una violación de PK (event_id repetido) o de un UniqueConstraint
    (vista de producto ya registrada en la sesión) cuenta como duplicado y no rompe la
    transacción ni el resto del batch. Una `catalog_visit` dentro de la ventana de 4 h
    del mismo visitante y negocio también es duplicado (ver `_claim_visit`); las de
    origen `ar_qr` no cuentan como visita, así que no abren ni consultan la ventana.
    Producto inexistente, de otro negocio o inactivo cuenta como rechazado.
    """
    product_ids = {e['product_id'] for e in validated_events if e.get('product_id')}
    products = {}
    if product_ids:
        # Una sola query para todo el batch; el filtro por negocio garantiza el aislamiento.
        products = dict(
            Product.objects.filter(business=business, is_active=True, id__in=product_ids)
            .values_list('id', 'name')
        )

    accepted = duplicates = rejected = 0
    for data in validated_events:
        product_id = data.get('product_id')
        metadata = {}
        if product_id is not None:
            if product_id not in products:
                rejected += 1
                continue
            metadata['product_name'] = products[product_id]
        source = normalize_source(data.get('source', ''))
        try:
            with transaction.atomic():
                if (
                    data['type'] == EventType.CATALOG_VISIT
                    and source != AnalyticsEvent.Source.AR_QR
                    and not _claim_visit(business, data['visitor_id'], timezone.now())
                ):
                    duplicates += 1
                    continue
                AnalyticsEvent.objects.create(
                    id=data['event_id'],
                    business=business,
                    product_id=product_id,
                    visitor_id=data['visitor_id'],
                    session_id=data['session_id'],
                    event_type=data['type'],
                    source=source,
                    action_type=data.get('action_type', ''),
                    engaged_ms=data.get('engaged_ms', 0),
                    client_occurred_at=data.get('occurred_at'),
                    metadata=metadata,
                )
        except IntegrityError:
            duplicates += 1
        else:
            accepted += 1
    return accepted, duplicates, rejected


# ------------------------------------------------------------ agregación

PULSE_DAYS = 7
# Períodos que ofrece el selector del widget ("7 días" / "30 días").
PULSE_ALLOWED_DAYS = (7, 30)
# Orden del ranking de productos: por vistas válidas o por tiempo medio activo.
PRODUCT_SORTS = ('views', 'time')
# El widget muestra 3 productos (Figma 6893:20581).
TOP_PRODUCTS_LIMIT = 3
DELETED_PRODUCT_NAME = 'Producto eliminado'


# Zona horaria por país (ISO alpha-2) cuando la ciudad no trae una válida.
COUNTRY_TIME_ZONES = {
    'VE': 'America/Caracas',
    'PY': 'America/Asuncion',
}


def _zone_or_none(name):
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _business_tz(business):
    """Zona horaria del negocio: la de su ciudad, la de su país o la por defecto."""
    city = business.city
    if city is not None:
        tz = _zone_or_none(city.timezone) or _zone_or_none(COUNTRY_TIME_ZONES.get(city.country.code2))
        if tz is not None:
            return tz
    return ZoneInfo(settings.DEFAULT_BUSINESS_TIME_ZONE)


def _iso_utc(value):
    if value is None:
        return None
    return value.astimezone(ZoneInfo('UTC')).strftime('%Y-%m-%dT%H:%M:%SZ')


def build_pulse(business, now=None, days=PULSE_DAYS, product_sort='views'):
    """Métricas del widget "Pulse" de un negocio. Días en la zona horaria del negocio.

    Visitas/orígenes/acciones/top productos cubren la ventana de `days` días locales
    (hoy incluido); `today` cubre solo el día local actual. Las `catalog_visit` de
    origen `ar_qr` no cuentan como visita; vistas y clics de producto sí.
    """
    tz = _business_tz(business)
    now = now or timezone.now()
    today = now.astimezone(tz).date()
    first_day = today - timedelta(days=days - 1)
    window_start = datetime.combine(first_day, time.min, tzinfo=tz)
    today_start = datetime.combine(today, time.min, tzinfo=tz)

    events = AnalyticsEvent.objects.filter(business=business)
    window = events.filter(received_at__gte=window_start, received_at__lte=now)
    counted_visits = events.filter(event_type=EventType.CATALOG_VISIT).exclude(
        source=AnalyticsEvent.Source.AR_QR)
    visits = counted_visits.filter(received_at__gte=window_start, received_at__lte=now)

    # Historial: visitas por fecha local, con ceros para los días sin actividad.
    per_day = {
        row['day']: row['visits']
        for row in visits.annotate(day=TruncDate('received_at', tzinfo=tz))
        .values('day').annotate(visits=Count('id')).order_by()
    }
    history = []
    for offset in range(days):
        day = first_day + timedelta(days=offset)
        history.append({'date': day.isoformat(), 'visits': per_day.get(day, 0)})

    today_stats = visits.filter(received_at__gte=today_start).aggregate(
        visits=Count('id'), unique_visitors=Count('visitor_id', distinct=True),
    )
    last_visit_at = counted_visits.aggregate(last=Max('received_at'))['last']

    sources = {AnalyticsEvent.Source.PUBLIC_LINK.value: 0, AnalyticsEvent.Source.QR.value: 0}
    for row in visits.values('source').annotate(n=Count('id')).order_by():
        # Filas viejas (direct/other/vacío) se cuentan como Link: Link + QR = total.
        sources[normalize_source(row['source'])] += row['n']

    actions = {key: 0 for key in AnalyticsEvent.ActionType.values}
    for row in window.filter(event_type=EventType.ACTION_CLICK).values('action_type').annotate(n=Count('id')).order_by():
        if row['action_type'] in actions:
            actions[row['action_type']] += row['n']

    return {
        'generated_at': _iso_utc(now),
        'timezone': tz.key,
        'days': days,
        'period': {'start': first_day.isoformat(), 'end': today.isoformat()},
        'today': {
            'visits': today_stats['visits'],
            'unique_visitors': today_stats['unique_visitors'],
            'last_visit_at': _iso_utc(last_visit_at),
        },
        'history': history,
        'sources': sources,
        'actions': actions,
        'top_products': _top_products(window, product_sort),
    }


def _first_images(product_ids):
    """Primera imagen (orden de la galería) de cada producto, como URL relativa."""
    images = {}
    media = ProductMedia.objects.filter(
        product_id__in=product_ids, media_type=ProductMedia.IMAGE,
    ).order_by('product_id', 'order', 'id').values_list('product_id', 'file')
    for product_id, file in media:
        images.setdefault(product_id, file)
    return {pid: ProductMedia._meta.get_field('file').storage.url(f) for pid, f in images.items() if f}


def _top_products(window, product_sort='views'):
    """Ranking por `product_view` (no por opens) con tiempo medio activo por vista.

    Dos queries agrupadas + una de nombres, sin importar cuántos productos haya.
    Un producto borrado (product NULL) se identifica por `metadata.product_name`.
    """
    name_expr = KeyTextTransform('product_name', 'metadata')
    product_events = window.filter(
        Q(event_type__in=[EventType.PRODUCT_VIEW, EventType.PRODUCT_ENGAGEMENT])
        | Q(event_type=EventType.ACTION_CLICK, action_type=AnalyticsEvent.ActionType.CTA)
    ).annotate(meta_name=name_expr)

    stats = defaultdict(lambda: {'views': 0, 'ms': 0, 'cta_clicks': 0, 'meta_name': None})
    rows = product_events.values('product_id', 'meta_name').annotate(
        views=Count('id', filter=Q(event_type=EventType.PRODUCT_VIEW)),
        ms=Sum('engaged_ms', filter=Q(event_type=EventType.PRODUCT_ENGAGEMENT)),
        cta_clicks=Count(
            'id',
            filter=Q(event_type=EventType.ACTION_CLICK, action_type=AnalyticsEvent.ActionType.CTA),
        ),
    ).order_by()
    for row in rows:
        key = row['product_id'] if row['product_id'] is not None else ('deleted', row['meta_name'])
        entry = stats[key]
        entry['views'] += row['views']
        entry['ms'] += row['ms'] or 0
        entry['cta_clicks'] += row['cta_clicks']
        entry['meta_name'] = entry['meta_name'] or row['meta_name']

    ranked = [(key, entry) for key, entry in stats.items() if entry['views'] > 0]
    if product_sort == 'time':
        # Tiempo medio por vista (ms/vistas); desempata por vistas.
        ranked.sort(key=lambda item: (
            -item[1]['ms'] / item[1]['views'], -item[1]['views'],
            str(item[1]['meta_name'] or ''), str(item[0]),
        ))
    else:
        ranked.sort(key=lambda item: (
            -item[1]['views'], -item[1]['ms'], str(item[1]['meta_name'] or ''), str(item[0]),
        ))
    ranked = ranked[:TOP_PRODUCTS_LIMIT]

    live_ids = [key for key, _ in ranked if not isinstance(key, tuple)]
    names = dict(Product.objects.filter(id__in=live_ids).values_list('id', 'name')) if live_ids else {}
    images = _first_images(live_ids) if live_ids else {}

    result = []
    for key, entry in ranked:
        views = entry['views']
        if isinstance(key, tuple):
            product_id, name = None, entry['meta_name'] or DELETED_PRODUCT_NAME
        else:
            product_id = key
            name = names.get(key) or entry['meta_name'] or DELETED_PRODUCT_NAME
        result.append({
            'product_id': product_id,
            'name': name,
            'image': images.get(product_id) if product_id is not None else None,
            'views': views,
            'cta_clicks': entry['cta_clicks'],
            # Redondeo half-up en enteros: ms totales / vistas válidas, en segundos.
            'average_engaged_seconds': (2 * entry['ms'] + 1000 * views) // (2000 * views),
        })
    return result
