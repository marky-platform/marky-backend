from django.db import migrations, models


class Migration(migrations.Migration):
    """Step 1 of 3: add the nullable code; 0026 fills it and 0027 makes it required and unique."""

    dependencies = [
        ('products', '0024_product_cta'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='public_code',
            field=models.CharField(blank=True, editable=False, max_length=6, null=True),
        ),
    ]
