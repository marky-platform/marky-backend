from django.db import migrations
from django.utils.text import slugify


# (code, nombre visible, nombres anteriores que se consideran el mismo atributo)
# `icon_key` coincide con `code` en el catálogo inicial.
ATTRIBUTES = [
    ('wifi', 'Red Wi-Fi', ['Wifi', 'Wi-Fi']),
    ('parking', 'Estacionamiento', []),
    ('valet-parking', 'Valet Parking', []),
    ('pet-friendly', 'Pet Friendly', ['Pet-friendly']),
    ('coworking', 'Coworking', []),
    ('delivery', 'Delivery', []),
    ('in-store-pickup', 'Retiro en local', []),
    ('digital-payment', 'Pago digital', ['Pagos digitales']),
    ('reservations', 'Reservas', []),
    ('made-to-order', 'Pedidos por encargo', []),
    ('advance-order', 'Pedido anticipado', []),
    ('pickup', 'PickUp', ['Pick Up', 'Pick-up']),
    ('events-catering', 'Eventos y catering', []),
    ('customizable', 'Personalizable', []),
    ('pos', 'POS', []),
    ('own-production', 'Producción propia', []),
]

CATALOG = {
    'commercial': [
        'wifi', 'parking', 'valet-parking', 'pet-friendly', 'coworking',
        'delivery', 'in-store-pickup', 'digital-payment', 'reservations',
    ],
    'entrepreneur': [
        'made-to-order', 'advance-order', 'pickup', 'events-catering',
        'customizable', 'digital-payment', 'pos', 'own-production',
    ],
}


def populate_catalog(apps, schema_editor):
    BranchAttribute = apps.get_model('business', 'BranchAttribute')
    Availability = apps.get_model('business', 'BranchAttributeAvailability')
    Branch = apps.get_model('business', 'Branch')
    Through = Branch.attributes.through

    by_code = {}
    for code, name, aliases in ATTRIBUTES:
        accepted = {value.lower() for value in [name, *aliases]}
        matches = [
            item for item in BranchAttribute.objects.order_by('id')
            if item.name.strip().lower() in accepted
        ]
        if matches:
            # Se conserva la fila más antigua (y su id); las variantes del mismo
            # nombre se fusionan en ella sin perder selecciones.
            attribute, duplicates = matches[0], matches[1:]
            for duplicate in duplicates:
                for branch_id in Through.objects.filter(
                    branchattribute_id=duplicate.pk
                ).values_list('branch_id', flat=True):
                    Through.objects.get_or_create(
                        branch_id=branch_id, branchattribute_id=attribute.pk
                    )
                duplicate.delete()
        else:
            attribute = BranchAttribute()
        attribute.code = code
        attribute.name = name
        attribute.icon_key = code
        attribute.save()
        by_code[code] = attribute

    # Atributos ajenos al catálogo: se conservan con un código propio y sin
    # disponibilidad, así no se ofrecen hasta que un administrador los asigne.
    for attribute in BranchAttribute.objects.filter(code=''):
        base = slugify(attribute.name)[:40] or 'attribute'
        code = base
        if BranchAttribute.objects.filter(code=code).exists():
            code = f'{base}-{attribute.pk}'
        attribute.code = code
        attribute.save(update_fields=['code'])

    for business_type, codes in CATALOG.items():
        for position, code in enumerate(codes, start=1):
            Availability.objects.update_or_create(
                attribute=by_code[code],
                business_type=business_type,
                defaults={'position': position},
            )


class Migration(migrations.Migration):

    dependencies = [
        ('business', '0011_branchattribute_metadata_and_availability'),
    ]

    operations = [
        migrations.RunPython(populate_catalog, migrations.RunPython.noop),
    ]
