import secrets

from django.db import migrations

# Frozen copy of the rules in products/public_codes.py (see _slug_backfill.py for why).
ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789'
CODE_LENGTH = 6


def backfill_public_codes(apps, schema_editor):
    """Step 2 of 3: give every product without a code a unique one; existing codes are kept."""
    Product = apps.get_model('products', 'Product')
    taken = set(Product.objects.exclude(public_code__isnull=True).values_list('public_code', flat=True))
    missing = list(Product.objects.filter(public_code__isnull=True).only('id'))
    for product in missing:
        while True:
            code = ''.join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
            if code not in taken:
                taken.add(code)
                product.public_code = code
                break
    Product.objects.bulk_update(missing, ['public_code'], batch_size=500)


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0025_product_public_code'),
    ]

    operations = [
        # Reverse is a no-op: populated codes are harmless on a rolled-back schema.
        migrations.RunPython(backfill_public_codes, migrations.RunPython.noop),
    ]
