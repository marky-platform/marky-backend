"""Stable public product URLs: public code, canonical path, aliases and visibility."""
from decimal import Decimal
from unittest import mock

from django.db import IntegrityError

from products import public_codes
from products.models import Product, ProductCategory
from utils.tests_base import MarkyAPITestCase


class PublicCodeHelperTests(MarkyAPITestCase):
    def test_generated_codes_are_six_valid_characters(self):
        for _ in range(50):
            code = public_codes.generate_public_code()
            self.assertTrue(public_codes.is_valid_public_code(code), code)

    def test_split_uses_the_last_hyphen_so_names_may_contain_hyphens(self):
        self.assertEqual(public_codes.split_public_path('panetone-de-chocolate-8f3k2z'), ('panetone-de-chocolate', '8f3k2z'))
        self.assertEqual(public_codes.split_public_path('x-8f3k2z'), ('x', '8f3k2z'))

    def test_split_rejects_malformed_segments(self):
        for segment in ['', 'sinCodigo', '-8f3k2z', 'nombre-8f3k2', 'nombre-8f3k2zz', 'nombre-8F3K2Z', 'nombre-0o1li1']:
            with self.subTest(segment=segment):
                self.assertIsNone(public_codes.split_public_path(segment))

    def test_prefix_falls_back_when_the_name_has_no_ascii(self):
        self.assertEqual(public_codes.build_public_path('寿司', 'abcdef'), 'producto-abcdef')
        self.assertIsNone(public_codes.build_public_path('Algo', None))


class ProductPublicCodeTests(MarkyAPITestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.user, cls.profile = cls.make_user('code_biz', 'code_biz@test.com')
        cls.other_user, cls.other_profile = cls.make_user('code_other', 'code_other@test.com')

    def _product(self, name='Panetone Chocolate', category=None, business=None, **extra):
        return Product.objects.create(
            name=name, description='D', price=Decimal('1.00'),
            business=business or self.profile, category=category, **extra,
        )

    def _get(self, segment, business=None):
        return self.client.get(
            f'/api/v1/public/business/{(business or self.profile).business_id}/product-path/{segment}/'
        )

    def test_create_assigns_a_valid_code_and_canonical_path(self):
        product = self._product()
        self.assertTrue(public_codes.is_valid_public_code(product.public_code))
        self.assertEqual(product.public_path, f'panetone-chocolate-{product.public_code}')

    def test_code_survives_renames_and_category_moves(self):
        category = ProductCategory.objects.create(business=self.profile, name='Dulces', icon='i')
        product = self._product()
        code = product.public_code
        product.name = 'Otro Nombre'
        product.category = category
        product.save()
        product.refresh_from_db()
        self.assertEqual(product.public_code, code)
        self.assertEqual(product.public_path, f'otro-nombre-{code}')

    def test_code_is_immutable(self):
        product = Product.objects.get(pk=self._product().pk)
        product.public_code = 'zzzzzz'
        with self.assertRaises(ValueError):
            product.save()

    def test_concurrent_code_collision_retries_with_another_code(self):
        first = self._product('Uno')
        second = Product(
            name='Dos', description='D', price=Decimal('1.00'), business=self.profile,
            public_code=first.public_code,
        )
        with mock.patch('products.models.generate_public_code', return_value='abcdef'):
            second.save()
        self.assertEqual(second.public_code, 'abcdef')
        self.assertNotEqual(second.public_code, first.public_code)

    def test_saving_a_deferred_instance_does_not_trip_the_immutability_check(self):
        product = self._product()
        code = product.public_code
        deferred = Product.objects.only('id', 'name').get(pk=product.pk)
        self.assertEqual(deferred.public_code, code)  # lazy-loads the field
        deferred.name = 'Renombrado'
        deferred.save()
        product.refresh_from_db()
        self.assertEqual(product.name, 'Renombrado')
        self.assertEqual(product.public_code, code)

    def test_changing_the_code_of_a_deferred_instance_is_still_rejected(self):
        product = self._product()
        deferred = Product.objects.only('id', 'name').get(pk=product.pk)
        deferred.public_code = 'zzzzzz'  # assigned without ever loading the stored one
        with self.assertRaises(ValueError):
            deferred.save()
        product.refresh_from_db()
        self.assertNotEqual(product.public_code, 'zzzzzz')

    def test_a_failed_insert_keeps_an_explicit_primary_key_when_retrying(self):
        first = self._product('Uno')
        explicit_pk = first.pk + 1000
        second = Product(
            pk=explicit_pk, name='Dos', description='D', price=Decimal('1.00'),
            business=self.profile, public_code=first.public_code,
        )
        with mock.patch('products.models.generate_public_code', return_value='abcdef'):
            second.save()
        self.assertEqual(second.pk, explicit_pk)
        self.assertEqual(Product.objects.get(pk=explicit_pk).public_code, 'abcdef')

    def test_database_rejects_duplicate_codes(self):
        first = self._product('Uno')
        second = self._product('Dos')
        with self.assertRaises(IntegrityError):
            Product.objects.filter(pk=second.pk).update(public_code=first.public_code)

    def test_by_path_resolves_and_exposes_the_canonical_path(self):
        product = self._product()
        response = self._get(product.public_path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['id'], product.id)
        self.assertEqual(response.data['public_code'], product.public_code)
        self.assertEqual(response.data['public_path'], product.public_path)

    def test_stale_prefix_still_resolves_to_the_same_product_with_current_path(self):
        product = self._product()
        old_path = product.public_path
        product.name = 'Nombre Nuevo'
        product.save()
        response = self._get(old_path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['public_path'], f'nombre-nuevo-{product.public_code}')

    def test_names_with_several_hyphens_resolve(self):
        product = self._product('Pan - de - Chocolate - XL')
        self.assertEqual(self._get(product.public_path).status_code, 200)

    def test_invalid_other_business_hidden_and_deleted_all_answer_the_same_404(self):
        mine = self._product('Mio')
        theirs = self._product('Ajeno', business=self.other_profile)
        hidden = self._product('Oculto', is_active=False)
        deleted = self._product('Borrado')
        deleted_path = deleted.public_path
        deleted.delete()
        bodies = []
        for segment in [
            'sin-codigo', 'nada-abcdef', theirs.public_path, hidden.public_path, deleted_path,
        ]:
            with self.subTest(segment=segment):
                response = self._get(segment)
                self.assertEqual(response.status_code, 404)
                bodies.append(response.json())
        self.assertEqual(len({str(body) for body in bodies}), 1)
        # The other business' product resolves under its own business.
        self.assertEqual(self._get(theirs.public_path, business=self.other_profile).status_code, 200)
        self.assertEqual(self._get(mine.public_path).status_code, 200)

    def test_unknown_business_is_404(self):
        self.assertEqual(
            self.client.get('/api/v1/public/business/no-existe/product-path/x-abcdef/').status_code, 404
        )

    def test_admin_and_catalog_payloads_expose_the_path(self):
        product = self._product()
        client = self.auth_client(self.user)
        detail = client.get(f'/api/v1/products/products/{product.id}/')
        self.assertEqual(detail.status_code, 200, detail.data)
        self.assertEqual(detail.data['public_path'], product.public_path)
        catalog = self.client.get(f'/api/v1/public/business/{self.profile.business_id}/catalog/')
        paths = [
            item['public_path']
            for category in catalog.data['results'] for item in category['products']
        ]
        self.assertIn(product.public_path, paths)


class BackfillMigrationTests(MarkyAPITestCase):
    def test_backfill_codes_only_products_without_one(self):
        from importlib import import_module

        from django.apps import apps

        backfill = import_module('products.migrations.0026_backfill_public_codes').backfill_public_codes
        _, profile = self.make_user('mig_biz', 'mig_biz@test.com')
        kept = Product.objects.create(name='Con codigo', description='D', price=Decimal('1'), business=profile)
        original = kept.public_code
        extra = Product.objects.create(name='Otro', description='D', price=Decimal('1'), business=profile)
        # Simulate legacy rows: the column is NOT NULL now, so just check idempotence and uniqueness.
        backfill(apps, None)
        backfill(apps, None)
        kept.refresh_from_db()
        self.assertEqual(kept.public_code, original)
        codes = list(Product.objects.values_list('public_code', flat=True))
        self.assertEqual(len(set(codes)), len(codes))
        self.assertTrue(extra.public_code in codes)
