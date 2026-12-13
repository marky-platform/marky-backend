from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('business', '0012_populate_attribute_catalog'),
    ]

    operations = [
        migrations.AlterField(
            model_name='branchattribute',
            name='code',
            field=models.SlugField(
                help_text='Identificador estable. No debe cambiar una vez creado.',
                max_length=50, unique=True,
            ),
        ),
    ]
