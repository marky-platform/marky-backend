from decimal import Decimal

from business.models import SocialMediaLink
from products.models import Product, ProductCtaLabel, ProductCtaType
from utils.tests_base import MarkyAPITestCase


class ProductCtaTests(MarkyAPITestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.user, cls.profile = cls.make_user('cta_business', 'cta@test.com')
        cls.other_user, cls.other_profile = cls.make_user(
            'other_cta_business', 'other-cta@test.com'
        )
        cls.whatsapp = SocialMediaLink.objects.create(
            business=cls.profile,
            platform='whatsapp',
            label='Pedidos',
            url='595981111111',
        )
        SocialMediaLink.objects.create(
            business=cls.other_profile,
            platform='whatsapp',
            label='Ajeno',
            url='595982222222',
        )

    def setUp(self):
        self.client = self.auth_client(self.user)

    def _create(self, **overrides):
        payload = {
            'name': 'Panettone',
            'description': 'Chocolate y naranja',
            'price': '10.00',
            'is_active': True,
            **overrides,
        }
        return self.client.post(
            '/api/v1/products/products/', payload, format='multipart'
        )

    def _public_detail(self, product):
        return self.client.get(
            f'/api/v1/public/business/{self.profile.business_id}/products/{product.id}/'
        )

    def test_whatsapp_cta_is_normalized_and_exposed_publicly(self):
        response = self._create(
            cta_enabled=True,
            cta_type=ProductCtaType.WHATSAPP,
            cta_label=ProductCtaLabel.INTERESTED,
            cta_destination='+595 981 111 111',
        )

        self.assertEqual(response.status_code, 201, response.data)
        product = Product.objects.get(name='Panettone')
        self.assertEqual(product.cta_destination, '595981111111')

        public = self._public_detail(product)
        self.assertEqual(public.status_code, 200)
        self.assertEqual(public.data['cta'], {
            'type': 'whatsapp',
            'label': 'interested',
            'label_text': 'Me interesa',
            'destination': '595981111111',
            'message': 'Me interesa: Panettone',
        })

    def test_order_whatsapp_uses_a_natural_prefilled_message(self):
        response = self._create(
            cta_enabled=True,
            cta_type=ProductCtaType.WHATSAPP,
            cta_label=ProductCtaLabel.ORDER_WHATSAPP,
            cta_destination='595981111111',
        )

        self.assertEqual(response.status_code, 201, response.data)
        product = Product.objects.get(name='Panettone')
        self.assertEqual(
            self._public_detail(product).data['cta']['message'],
            'Quiero hacer un pedido: Panettone',
        )

    def test_more_info_whatsapp_uses_a_natural_prefilled_message(self):
        response = self._create(
            cta_enabled=True,
            cta_type=ProductCtaType.WHATSAPP,
            cta_label=ProductCtaLabel.MORE_INFO,
            cta_destination='595981111111',
        )

        self.assertEqual(response.status_code, 201, response.data)
        product = Product.objects.get(name='Panettone')
        self.assertEqual(
            self._public_detail(product).data['cta']['message'],
            'Quiero más información sobre: Panettone',
        )

    def test_rejects_unconfigured_whatsapp_and_label_from_other_cta_type(self):
        foreign = self._create(
            cta_enabled=True,
            cta_type=ProductCtaType.WHATSAPP,
            cta_label=ProductCtaLabel.INTERESTED,
            cta_destination='595982222222',
        )
        wrong_label = self._create(
            name='Otro',
            cta_enabled=True,
            cta_type=ProductCtaType.WHATSAPP,
            cta_label=ProductCtaLabel.BUY_NOW,
            cta_destination='595981111111',
        )

        self.assertEqual(foreign.status_code, 400)
        self.assertIn('cta_destination', foreign.data)
        self.assertEqual(wrong_label.status_code, 400)
        self.assertIn('cta_label', wrong_label.data)

    def test_external_cta_requires_absolute_http_url(self):
        invalid = self._create(
            cta_enabled=True,
            cta_type=ProductCtaType.EXTERNAL_LINK,
            cta_label=ProductCtaLabel.BUY_NOW,
            cta_destination='javascript:alert(1)',
        )
        valid = self._create(
            name='Torta',
            cta_enabled=True,
            cta_type=ProductCtaType.EXTERNAL_LINK,
            cta_label=ProductCtaLabel.BUY_NOW,
            cta_destination='https://checkout.example.com/torta',
        )

        self.assertEqual(invalid.status_code, 400)
        self.assertIn('cta_destination', invalid.data)
        self.assertEqual(valid.status_code, 201, valid.data)
        product = Product.objects.get(name='Torta')
        self.assertEqual(
            self._public_detail(product).data['cta']['destination'],
            'https://checkout.example.com/torta',
        )

    def test_disabling_cta_clears_every_persisted_field(self):
        product = Product.objects.create(
            name='Producto',
            description='Desc',
            price=Decimal('10.00'),
            business=self.profile,
            cta_enabled=True,
            cta_type=ProductCtaType.WHATSAPP,
            cta_label=ProductCtaLabel.ORDER_WHATSAPP,
            cta_destination='595981111111',
        )

        response = self.client.patch(
            f'/api/v1/products/products/{product.id}/',
            {'cta_enabled': False},
            format='multipart',
        )

        self.assertEqual(response.status_code, 200, response.data)
        product.refresh_from_db()
        self.assertFalse(product.cta_enabled)
        self.assertIsNone(product.cta_type)
        self.assertIsNone(product.cta_label)
        self.assertIsNone(product.cta_destination)

    def test_replacing_channels_clears_ctas_for_removed_numbers_only(self):
        removed = Product.objects.create(
            name='Removed', description='Desc', price=Decimal('10.00'),
            business=self.profile, cta_enabled=True,
            cta_type=ProductCtaType.WHATSAPP,
            cta_label=ProductCtaLabel.ORDER_WHATSAPP,
            cta_destination='595981111111',
        )
        kept_channel = SocialMediaLink.objects.create(
            business=self.profile, platform='whatsapp', label='Eventos',
            url='595983333333', order=1,
        )
        kept = Product.objects.create(
            name='Kept', description='Desc', price=Decimal('10.00'),
            business=self.profile, cta_enabled=True,
            cta_type=ProductCtaType.WHATSAPP,
            cta_label=ProductCtaLabel.MORE_INFO,
            cta_destination=kept_channel.url,
        )

        response = self.client.post(
            '/api/v1/business/social-media-links/bulk-update/',
            {'channels': [{
                'platform': 'whatsapp',
                'label': 'Eventos',
                'url': '+595 983 333 333',
            }]},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        removed.refresh_from_db()
        kept.refresh_from_db()
        self.assertFalse(removed.cta_enabled)
        self.assertIsNone(removed.cta_destination)
        self.assertTrue(kept.cta_enabled)
        self.assertEqual(kept.cta_destination, '595983333333')

    def test_public_serializer_hides_cta_if_channel_was_deleted_outside_api(self):
        product = Product.objects.create(
            name='Defensive', description='Desc', price=Decimal('10.00'),
            business=self.profile, cta_enabled=True,
            cta_type=ProductCtaType.WHATSAPP,
            cta_label=ProductCtaLabel.ORDER_WHATSAPP,
            cta_destination=self.whatsapp.url,
        )
        SocialMediaLink.objects.filter(pk=self.whatsapp.pk).delete()

        response = self._public_detail(product)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['cta'])
