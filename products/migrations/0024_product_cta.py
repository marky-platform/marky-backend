from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0023_category_order_tiebreaker'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='cta_destination',
            field=models.CharField(blank=True, max_length=2048, null=True),
        ),
        migrations.AddField(
            model_name='product',
            name='cta_enabled',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='product',
            name='cta_label',
            field=models.CharField(
                blank=True,
                choices=[
                    ('order_whatsapp', 'Pedir en WhatsApp'),
                    ('interested', 'Me interesa'),
                    ('more_info', 'Más información'),
                    ('buy_now', 'Comprar ahora'),
                ],
                max_length=20,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name='product',
            name='cta_type',
            field=models.CharField(
                blank=True,
                choices=[
                    ('whatsapp', 'WhatsApp'),
                    ('external_link', 'Enlace externo'),
                ],
                max_length=20,
                null=True,
            ),
        ),
        migrations.AddConstraint(
            model_name='product',
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        cta_enabled=False,
                        cta_destination__isnull=True,
                        cta_label__isnull=True,
                        cta_type__isnull=True,
                    )
                    | models.Q(
                        cta_enabled=True,
                        cta_destination__isnull=False,
                        cta_label__isnull=False,
                        cta_type__isnull=False,
                    )
                ),
                name='product_cta_complete_or_disabled',
            ),
        ),
    ]
