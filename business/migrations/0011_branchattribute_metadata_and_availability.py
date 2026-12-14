from django.db import migrations, models
import django.db.models.deletion


BUSINESS_TYPES = [('commercial', 'Comercial'), ('entrepreneur', 'Emprendedor')]

ICON_KEYS = [
    ('wifi', 'Wi-Fi'),
    ('parking', 'Estacionamiento'),
    ('valet-parking', 'Valet parking'),
    ('pet-friendly', 'Mascotas'),
    ('coworking', 'Coworking'),
    ('delivery', 'Delivery'),
    ('in-store-pickup', 'Retiro en local'),
    ('digital-payment', 'Pago digital'),
    ('reservations', 'Reservas'),
    ('made-to-order', 'Por encargo'),
    ('advance-order', 'Pedido anticipado'),
    ('pickup', 'PickUp'),
    ('events-catering', 'Eventos y catering'),
    ('customizable', 'Personalizable'),
    ('pos', 'POS'),
    ('own-production', 'Producción propia'),
    ('default', 'Genérico'),
]


class Migration(migrations.Migration):

    dependencies = [
        ('business', '0010_branch_single_headquarter'),
    ]

    operations = [
        # `code` nace vacío y sin unicidad; 0012 lo completa y 0013 la agrega.
        migrations.AddField(
            model_name='branchattribute',
            name='code',
            field=models.CharField(blank=True, default='', max_length=50),
        ),
        migrations.AddField(
            model_name='branchattribute',
            name='icon_key',
            field=models.CharField(choices=ICON_KEYS, default='default', max_length=30),
        ),
        migrations.AddField(
            model_name='branchattribute',
            name='is_active',
            field=models.BooleanField(default=True),
        ),
        migrations.CreateModel(
            name='BranchAttributeAvailability',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('business_type', models.CharField(choices=BUSINESS_TYPES, max_length=20)),
                ('position', models.PositiveIntegerField(default=0)),
                ('attribute', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='availabilities', to='business.branchattribute')),
            ],
            options={
                'verbose_name': 'Disponibilidad por tipo de negocio',
                'verbose_name_plural': 'Disponibilidad por tipo de negocio',
                'ordering': ['business_type', 'position', 'attribute_id'],
                'constraints': [models.UniqueConstraint(fields=('attribute', 'business_type'), name='uniq_attribute_availability_type')],
            },
        ),
    ]
