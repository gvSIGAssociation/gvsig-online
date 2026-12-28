from django.contrib import admin
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from gvsigol_services.download_clip import layer_has_polygon_geometry, resolve_clip_label
from gvsigol_services.models import DownloadClipLayer


@admin.register(DownloadClipLayer)
class DownloadClipLayerAdmin(admin.ModelAdmin):
    list_display = ('id', 'label', 'layer', 'order', 'active')
    list_editable = ('order', 'active', 'label')
    list_filter = ('active',)
    search_fields = ('label', 'layer__title', 'layer__name', 'layer__datastore__workspace__name')
    ordering = ('order', 'id')
    raw_id_fields = ('layer',)

    def save_model(self, request, obj, form, change):
        layer = obj.layer
        if layer and not layer_has_polygon_geometry(layer):
            raise ValidationError(
                _('Only polygonal layers (Polygon / MultiPolygon) can be used as quick filters.')
            )
        obj.label = resolve_clip_label(obj.label, layer) if layer else obj.label
        super().save_model(request, obj, form, change)
