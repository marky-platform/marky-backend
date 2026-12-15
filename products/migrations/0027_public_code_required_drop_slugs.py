from django.db import migrations, models

import products.public_codes


class Migration(migrations.Migration):
    """Step 3 of 3: the code becomes the only stored URL identifier; category and product slugs go."""

    dependencies = [
        ('products', '0026_backfill_public_codes'),
    ]

    operations = [
        migrations.AlterField(
            model_name='product',
            name='public_code',
            field=models.CharField(
                default=products.public_codes.generate_public_code, editable=False, max_length=6, unique=True,
            ),
        ),
        migrations.RemoveConstraint(model_name='product', name='unique_product_slug_per_category'),
        migrations.RemoveConstraint(model_name='product', name='unique_uncategorized_product_slug_per_business'),
        migrations.RemoveConstraint(model_name='productcategory', name='unique_category_slug_per_business'),
        migrations.RemoveField(model_name='product', name='slug'),
        migrations.RemoveField(model_name='productcategory', name='slug'),
    ]
