from django.urls import path
from gvsigol_symbology import views as symbology_views
from gvsigol_symbology import editor_api

urlpatterns = [    
    path('style_layer_list/', symbology_views.style_layer_list, name='style_layer_list'),
    path('style_layer_update/<int:layer_id>/<int:style_id>/', symbology_views.style_layer_update, name='style_layer_update'),
    path('style_layer_delete/', symbology_views.style_layer_delete, name='style_layer_delete'),
    path('select_legend_type/<int:layer_id>/', symbology_views.select_legend_type, name='select_legend_type'),
    path('sld_import/<int:layer_id>/', symbology_views.sld_import, name='sld_import'),
    path('style_copy/<int:layer_id>/', symbology_views.style_copy, name='style_copy'),
    path('style_copy_sources/<int:layer_id>/', symbology_views.style_copy_sources, name='style_copy_sources'),
    path('style_copy_check/<int:layer_id>/', symbology_views.style_copy_check, name='style_copy_check'),
    path('sld_download/<int:style_id>/', symbology_views.sld_download, name='sld_download'),
    
    path('unique_symbol_add/<int:layer_id>/', symbology_views.unique_symbol_add, name='unique_symbol_add'),
    path('unique_symbol_update/<int:layer_id>/<int:style_id>/', symbology_views.unique_symbol_update, name='unique_symbol_update'),
    path('area_aggregation_add/<int:layer_id>/', symbology_views.area_aggregation_add, name='area_aggregation_add'),
    path('area_aggregation_update/<int:layer_id>/<int:style_id>/', symbology_views.area_aggregation_update, name='area_aggregation_update'),
    path('multiscale_add/<int:layer_id>/', symbology_views.multiscale_add, name='multiscale_add'),
    path('multiscale_update/<int:layer_id>/<int:style_id>/', symbology_views.multiscale_update, name='multiscale_update'),

    path('map_heat_add/<int:layer_id>/', symbology_views.map_heat_add, name='map_heat_add'),
    path('map_heat_update/<int:layer_id>/<int:style_id>/', symbology_views.map_heat_update, name='map_heat_update'),
    
    path('unique_values_add/<int:layer_id>/', symbology_views.unique_values_add, name='unique_values_add'),
    path('unique_values_add/<int:layer_id>/<int:style_id>/', symbology_views.unique_values_add, name='unique_values_add_with_style_id'),
    path('unique_values_update/<int:layer_id>/<int:style_id>/', symbology_views.unique_values_update, name='unique_values_update'),
    path('get_unique_values/', symbology_views.get_unique_values, name='symbology_get_unique_values'),
    
    path('intervals_add/<int:layer_id>/', symbology_views.intervals_add, name='intervals_add'),
    path('intervals_update/<int:layer_id>/<int:style_id>/', symbology_views.intervals_update, name='intervals_update'),
    path('update_preview/<int:layer_id>/', symbology_views.update_preview, name='update_preview'),
    path('remove_temporal_preview/', symbology_views.remove_temporal_preview, name='remove_temporal_preview'),
    path('get_minmax_values/', symbology_views.get_minmax_values, name='get_minmax_values'),
    
    path('expressions_add/<int:layer_id>/', symbology_views.expressions_add, name='expressions_add'),
    path('expressions_update/<int:layer_id>/<int:style_id>/', symbology_views.expressions_update, name='expressions_update'),
    
    path('custom_add/<int:layer_id>/', symbology_views.custom_add, name='custom_add'),
    path('custom_update/<int:layer_id>/<int:style_id>/', symbology_views.custom_update, name='custom_update'),
    
    
    path('clustered_points_add/<int:layer_id>/', symbology_views.clustered_points_add, name='clustered_points_add'),
    path('clustered_points_update/<int:layer_id>/<int:style_id>/', symbology_views.clustered_points_update, name='clustered_points_update'),
    
    path('color_table_add/<int:layer_id>/', symbology_views.color_table_add, name='color_table_add'),
    path('color_table_update/<int:layer_id>/<int:style_id>/', symbology_views.color_table_update, name='color_table_update'),
    
    path('color_ramp_add/<int:color_ramp_folder_id>/', symbology_views.color_ramp_add, name='color_ramp_add'),
    path('color_ramp_update/<int:color_ramp_id>/', symbology_views.color_ramp_update, name='color_ramp_update'),
    path('color_ramp_delete/<int:color_ramp_id>/', symbology_views.color_ramp_delete, name='color_ramp_delete'),
    path('color_ramp_library_list/', symbology_views.color_ramp_library_list, name='color_ramp_library_list'),
    path('color_ramp_library_add/', symbology_views.color_ramp_library_add, name='color_ramp_library_add'),
    path('color_ramp_library_update/<int:color_ramp_library_id>/', symbology_views.color_ramp_library_update, name='color_ramp_library_update'),
    path('color_ramp_library_import/', symbology_views.color_ramp_library_import, name='color_ramp_library_import'),
    path('color_ramp_library_export/<int:color_ramp_library_id>/', symbology_views.color_ramp_library_export, name='color_ramp_library_export'),
    path('color_ramp_library_delete/<int:color_ramp_library_id>/', symbology_views.color_ramp_library_delete, name='color_ramp_library_delete'),   
    path('color_ramp_folder_add/<int:color_ramp_library_id>/', symbology_views.color_ramp_folder_add, name='color_ramp_folder_add'),
    path('color_ramp_folder_update/<int:color_ramp_folder_id>/', symbology_views.color_ramp_folder_update, name='color_ramp_folder_update'),
    path('color_ramp_folder_delete/<int:color_ramp_folder_id>/', symbology_views.color_ramp_folder_delete, name='color_ramp_folder_delete'),   
    
    
    path('library_list/', symbology_views.library_list, name='library_list'),
    path('library_add/', symbology_views.library_add, name='library_add'),
    path('library_update/<int:library_id>/', symbology_views.library_update, name='library_update'),
    path('library_import/', symbology_views.library_import, name='library_import'),
    path('library_export/<int:library_id>/', symbology_views.library_export, name='library_export'),
    path('library_delete/<int:library_id>/', symbology_views.library_delete, name='library_delete'),   
    path('symbol_add/<int:library_id>/<symbol_type>/', symbology_views.symbol_add, name='symbol_add'),
    path('symbol_update/<int:symbol_id>/', symbology_views.symbol_update, name='symbol_update'),
    path('symbol_delete/', symbology_views.symbol_delete, name='symbol_delete'),
    path('get_symbols_from_library/', symbology_views.get_symbols_from_library, name='get_symbols_from_library'),
    path('get_folders_from_library/', symbology_views.get_folders_from_library, name='get_folders_from_library'),
    path('get_ramps_from_folder/', symbology_views.get_ramps_from_folder, name='get_ramps_from_folder'),
    
    path('get_wfs_style/', symbology_views.get_wfs_style, name='get_wfs_style'),
    path('geoserver_proxy/', symbology_views.geoserver_proxy_view, name='symbology_geoserver_proxy'),
    path('symbol_preview/', symbology_views.symbol_preview_view, name='symbology_symbol_preview'),

    
    path('get_raster_statistics/<int:layer_id>/', symbology_views.get_raster_statistics, name='get_raster_statistics'),

    # API JSON del editor de simbología del visor (ver editor_api.py). Las URL anteriores no cambian.
    path('api/v1/layers/<int:layer_id>/styles/', editor_api.LayerStylesView.as_view(), name='symbology_api_layer_styles'),
    path('api/v1/layers/<int:layer_id>/styles/<int:style_id>/', editor_api.StyleDetailView.as_view(), name='symbology_api_style_detail'),
    path('api/v1/layers/<int:layer_id>/styles/<int:style_id>/default/', editor_api.StyleDefaultView.as_view(), name='symbology_api_style_default'),
    path('api/v1/layers/<int:layer_id>/preview/', editor_api.PreviewView.as_view(), name='symbology_api_preview'),
    path('api/v1/layers/<int:layer_id>/styles/<int:style_id>/sld/', editor_api.StyleSldView.as_view(), name='symbology_api_style_sld'),
    path('api/v1/layers/<int:layer_id>/sld-import/', editor_api.SldImportView.as_view(), name='symbology_api_sld_import'),
    path('api/v1/layers/<int:layer_id>/copy-sources/', editor_api.CopySourcesView.as_view(), name='symbology_api_copy_sources'),
    path('api/v1/layers/<int:layer_id>/copy-check/', editor_api.CopyCheckView.as_view(), name='symbology_api_copy_check'),
    path('api/v1/layers/<int:layer_id>/copy/', editor_api.CopyStyleView.as_view(), name='symbology_api_copy'),
    path('api/v1/layers/<int:layer_id>/raster-stats/', editor_api.RasterStatsView.as_view(), name='symbology_api_raster_stats'),
    path('api/v1/layers/<int:layer_id>/editor-conf/', editor_api.EditorConfView.as_view(), name='symbology_api_editor_conf'),
    path('api/v1/layers/<int:layer_id>/unique-values/', editor_api.UniqueValuesView.as_view(), name='symbology_api_unique_values'),
    path('api/v1/layers/<int:layer_id>/minmax/', editor_api.MinMaxView.as_view(), name='symbology_api_minmax'),
    path('api/v1/layers/<int:layer_id>/aggregation-zones/', editor_api.AggregationZonesView.as_view(), name='symbology_api_aggregation_zones'),
    path('api/v1/presets/', editor_api.PresetsView.as_view(), name='symbology_api_presets'),
    path('api/v1/libraries/', editor_api.LibrariesView.as_view(), name='symbology_api_libraries'),
    path('api/v1/libraries/<int:library_id>/symbols/', editor_api.LibrarySymbolsView.as_view(), name='symbology_api_library_symbols'),
    path('api/v1/ramp-libraries/', editor_api.RampLibrariesView.as_view(), name='symbology_api_ramp_libraries'),
    path('api/v1/ramp-libraries/<int:library_id>/', editor_api.RampLibraryView.as_view(), name='symbology_api_ramp_library'),
    
    
]