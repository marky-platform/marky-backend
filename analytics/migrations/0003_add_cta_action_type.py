from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):

    dependencies = [
        ('analytics', '0002_catalog_visit_window'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='analyticsevent',
            name='ae_action_type_only_for_clicks',
        ),
        migrations.AddConstraint(
            model_name='analyticsevent',
            constraint=models.CheckConstraint(
                condition=(
                    Q(event_type='action_click', action_type__in=[
                        'location', 'whatsapp', 'instagram', 'other', 'cta',
                    ])
                    | (~Q(event_type='action_click') & Q(action_type=''))
                ),
                name='ae_action_type_only_for_clicks',
            ),
        ),
    ]
