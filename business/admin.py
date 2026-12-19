from django.contrib import admin
from .models import (
    BusinessCategory, Currency, BusinessProfile, BranchAttribute,
    BranchAttributeAvailability,
)


class BranchAttributeAvailabilityInline(admin.TabularInline):
    model = BranchAttributeAvailability
    extra = 0


@admin.register(BranchAttribute)
class BranchAttributeAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'icon_key', 'is_active', 'business_types')
    list_editable = ('is_active',)
    list_filter = ('is_active', 'availabilities__business_type')
    search_fields = ('name', 'code')
    inlines = [BranchAttributeAvailabilityInline]

    def get_readonly_fields(self, request, obj=None):
        # El código es el identificador estable: solo se define al crear.
        return ('code',) if obj else ()

    def get_prepopulated_fields(self, request, obj=None):
        return {} if obj else {'code': ('name',)}

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('availabilities')

    @admin.display(description='Tipos de negocio (posición)')
    def business_types(self, obj):
        return ', '.join(
            f'{item.get_business_type_display()} ({item.position})'
            for item in obj.availabilities.all()
        ) or '—'


@admin.register(BusinessCategory)
class BusinessCategoryAdmin(admin.ModelAdmin):
    list_display = ('id', 'name',)
    search_fields = ('name',)


@admin.register(Currency)
class CurrencyAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'code')
    search_fields = ('name', 'code')


@admin.register(BusinessProfile)
class BusinessProfileAdmin(admin.ModelAdmin):
    list_display = ('id', 'business_id', 'user', 'city',)
    search_fields = ('business_id', 'user__username', 'city__name', )
    list_filter = ('city', )

