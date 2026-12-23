import uuid
from django.urls import path, register_converter
from django.views.i18n import JavaScriptCatalog
from gvsigol_plugin_geoetl import views


class UUIDConverter:
    regex = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'

    def to_python(self, value):
        return uuid.UUID(value)

    def to_url(self, value):
        return str(value)


register_converter(UUIDConverter, 'uuid')

from gvsigol_plugin_geoetl import views_templates
from gvsigol_plugin_geoetl import views_api
from gvsigol_plugin_geoetl.assistant.views import (
    etl_assistant, etl_assistant_cancel, etl_assistant_columns, etl_assistant_options, etl_assistant_stream,
)

urlpatterns = [
    # Plantillas de procesos («Nuevo › Desde plantilla…»)
    path('etl/templates/realtime/probe/', views_templates.etl_template_realtime_probe, name='etl_template_realtime_probe'),
    path('etl/templates/realtime/create/', views_templates.etl_template_realtime_create, name='etl_template_realtime_create'),
    path('etl/get_conf/', views.get_conf, name='geoetl_get_conf'),
    path('etl/etl_canvas/', views.etl_canvas, name='etl_canvas'),
    path('etl/etl_assistant/', etl_assistant, name='etl_assistant'),
    path('etl/etl_assistant/stream/', etl_assistant_stream, name='etl_assistant_stream'),
    path('etl/etl_assistant/cancel/', etl_assistant_cancel, name='etl_assistant_cancel'),
    path('etl/etl_assistant/options/', etl_assistant_options, name='etl_assistant_options'),
    path('etl/etl_assistant/columns/', etl_assistant_columns, name='etl_assistant_columns'),
    path('etl/to_etl_canvas/', views.etl_canvas, name='to_etl_canvas'),
    path('etl/etl_read_canvas/', views.etl_read_canvas, name='etl_read_canvas'),
    path('etl/etl_sheet_excel/', views.etl_sheet_excel, name='etl_sheet_excel'),
    path('etl/etl_schema_excel/', views.etl_schema_excel, name='etl_schema_excel'),
    path('etl/etl_schema_shape/', views.etl_schema_shape, name='etl_schema_shape'),
    path('etl/etl_schema_gpkg/', views.etl_schema_gpkg, name='etl_schema_gpkg'),

    path('etl/test_conexion/', views.test_conexion, name='test_conexion'),
    # save_conexion eliminado - las conexiones se gestionan desde gvsigol_services
    path('etl/etl_schema_csv/', views.etl_schema_csv, name='etl_schema_csv'),
    path('etl/etl_schema_raster/', views.etl_schema_raster, name='etl_schema_raster'),
    path('etl/etl_raster_publish_targets/', views.etl_raster_publish_targets, name='etl_raster_publish_targets'),
    path('etl/etl_layer_publish_targets/', views.etl_layer_publish_targets, name='etl_layer_publish_targets'),
    path('etl/etl_models_list/', views.etl_models_list, name='etl_models_list'),
    path('etl/etl_models_delete/', views.etl_models_delete, name='etl_models_delete'),
    path('etl/etl_workspace_list/', views.etl_workspace_list, name='etl_workspace_list'),
    path('etl/etl_workspace_add/', views.etl_workspace_add, name='etl_workspace_add'),
    path('etl/etl_workspace_delete/', views.etl_workspace_delete, name='etl_workspace_delete'),
    path('etl/etl_workspace_download/', views.etl_workspace_download, name='etl_workspace_download'),
    path('etl/etl_workspace_upload/', views.etl_workspace_upload, name='etl_workspace_upload'),
    path('etl/etl_workspace_update/', views.etl_workspace_update, name='etl_workspace_update'),
    path('etl/etl_concatenate_workspace_update/', views.etl_concatenate_workspace_update, name='etl_concatenate_workspace_update'),
    path('etl/etl_concat_workspaces/', views.etl_concat_workspaces, name='etl_concat_workspaces'),
    path('etl/get_workspaces/', views.get_workspaces, name='get_workspaces'),
    path('etl/etl_current_canvas_status/', views.etl_current_canvas_status, name='etl_current_canvas_status'),
    path('etl/etl_list_canvas_status/', views.etl_list_canvas_status, name='etl_list_canvas_status'),
    path('etl/etl_task_status/<str:task_id>/', views.etl_task_status, name='etl_task_status'),
    path('etl/etl_stop_canvas/', views.etl_stop_canvas, name='etl_stop_canvas'),
    path('etl/etl_run_history/', views.etl_run_history, name='etl_run_history'),
    path('etl/history/', views.etl_run_history_page, name='etl_run_history_page'),
    # Versiones de cada proceso
    path('etl/versions/<int:id_ws>/', views.etl_versions_page, name='etl_versions_page'),
    path('etl/versions/<int:id_ws>/list/', views.etl_versions_list, name='etl_versions_list'),
    path('etl/versions/<int:id_ws>/diff/', views.etl_versions_diff, name='etl_versions_diff'),
    path('etl/versions/<int:id_ws>/restore/', views.etl_versions_restore, name='etl_versions_restore'),
    path('etl/versions/<int:id_ws>/<int:number>/download/', views.etl_versions_download, name='etl_versions_download'),
    # Lanzar procesos desde fuera (API con token por proceso) y su gestión desde la lista
    path('etl/api/workflows/<int:id_ws>/run/', views_api.WorkflowRunView.as_view(), name='etl_api_workflow_run'),
    path('etl/api/workflows/<int:id_ws>/status/', views_api.WorkflowStatusView.as_view(), name='etl_api_workflow_status'),
    path('etl/etl_api_settings/', views_api.etl_api_settings, name='etl_api_settings'),
    path('etl/etl_ai_action_generate/', views.etl_ai_action_generate, name='etl_ai_action_generate'),
    path('etl/etl_ai_action_suggest_schema/', views.etl_ai_action_suggest_schema, name='etl_ai_action_suggest_schema'),
    path('etl/etl_ai_action_suggest_from_instruction/', views.etl_ai_action_suggest_from_instruction, name='etl_ai_action_suggest_from_instruction'),
    path('etl/etl_ai_text_suggest/', views.etl_ai_text_suggest, name='etl_ai_text_suggest'),

    path('etl/etl_owners_oracle/', views.etl_owners_oracle, name='etl_owners_oracle'),
    path('etl/etl_tables_oracle/', views.etl_tables_oracle, name='etl_tables_oracle'),
    path('etl/etl_schema_oracle/', views.etl_schema_oracle, name='etl_schema_oracle'),
    path('etl/etl_proced_indenova/', views.etl_proced_indenova, name='etl_proced_indenova'),
    path('etl/etl_schema_indenova/', views.etl_schema_indenova, name='etl_schema_indenova'),
    path('etl/etl_schema_postgresql/', views.etl_schema_postgresql, name='etl_schema_postgresql'),
    path('etl/etl_schema_kml/', views.etl_schema_kml, name='etl_schema_kml'),
    path('etl/etl_schemas_name_postgres/', views.etl_schemas_name_postgres, name='etl_schemas_name_postgres'),
    path('etl/etl_table_name_postgres/', views.etl_table_name_postgres, name='etl_table_name_postgres'),
    path('etl/etl_workspace_is_running/', views.etl_workspace_is_running, name='etl_workspace_is_running'),
    path('etl/etl_clean_tmp_tables/', views.etl_clean_tmp_tables, name='etl_clean_tmp_tables'),
    path('etl/get_workspace_parameters/', views.get_workspace_parameters, name='get_workspace_parameters'),
    path('etl/set_workspace_parameters/', views.set_workspace_parameters, name='set_workspace_parameters'),
    path('etl/etl_entities_segex/', views.etl_entities_segex, name='etl_entities_segex'),
    path('etl/etl_types_segex/', views.etl_types_segex, name='etl_types_segex'),
    path('etl/etl_enterapi_last_download/', views.etl_enterapi_last_download, name='etl_enterapi_last_download'),
    path('etl/etl_cadastral_data/', views.etl_cadastral_data, name='etl_cadastral_data'),
    path('etl/etl_schema_json/', views.etl_schema_json, name='etl_schema_json'),
    path('etl/etl_arcgis/', views.etl_arcgis_service, name='etl_arcgis'),
    path('etl/etl_schema_sensors/', views.etl_schema_sensors, name='etl_schema_sensors'),
    path('etl/etl_schema_padron_alba/', views.etl_schema_padron_alba, name='etl_schema_padron_alba'),
    path('etl/etl_xml_tags/', views.etl_xml_tags, name='etl_xml_tags'),
    path('etl/etl_workspaces_roles/', views.etl_workspaces_roles, name='etl_workspaces_roles'),
    path('etl/permissons_tab/<int:id_wks>/', views.permissons_tab, name='permissons_tab'),
    path('etl/etl_schemas_sqlserver/', views.etl_schemas_sqlserver, name='etl_schemas_sqlserver'),
    path('etl/etl_tables_sqlserver/', views.etl_tables_sqlserver, name='etl_tables_sqlserver'),
    path('etl/etl_data_schema_sqlserver/', views.etl_data_schema_sqlserver, name='etl_data_schema_sqlserver'),
    path('etl/get_emails/', views.get_emails, name='get_emails'),
    path('etl/get_status_msg/', views.get_status_msg, name='get_status_msg'),
    path('etl/etl_schema_padron_atm/', views.etl_schema_padron_atm, name='etl_schema_padron_atm'),
    path('etl/settings/update_ttl/', views.update_ttl, name='update_ttl'),
    path('etl/etl_sharepoint_drives/', views.etl_sharepoint_drives, name='etl_sharepoint_drives'),
    path('etl/etl_sharepoint_browse/', views.etl_sharepoint_browse, name='etl_sharepoint_browse'),
    path('etl/etl_sharepoint_sheets/', views.etl_sharepoint_sheets, name='etl_sharepoint_sheets'),
    path('etl/etl_schema_sharepoint/', views.etl_schema_sharepoint, name='etl_schema_sharepoint'),

    # Visualizer API — session config & raw GeoJSON batch loader for map display
    path('etl/visualizer/<uuid:session_id>/config/', views.etl_visualizer_config, name='etl_visualizer_config'),
    path('etl/visualizer/layer/<int:layer_id>/features/', views.etl_visualizer_layer_features, name='etl_visualizer_layer_features'),

    # Featureapi-compatible proxy endpoints for ETL Visualizer layers
    # (DataTable, Filter, PopupInfo in @scolab/common)
    # plugin_geoetl resolves ETLVisualizerLayer and delegates SQL logic to plugin_featureapi
    path('etl/geojson/<int:layer_id>/layers/<str:dummy>/features/', views.etl_geojson_features, name='etl_geojson_features'),
    path('etl/geojson/<int:layer_id>/layers/<str:dummy>/fieldoptions/', views.etl_geojson_fieldoptions, name='etl_geojson_fieldoptions'),
    path('etl/geojson/<int:layer_id>/layers/<str:dummy>/fieldoptions-paginated/', views.etl_geojson_fieldoptions_paginated, name='etl_geojson_fieldoptions_paginated'),
    path('etl/geojson/<int:layer_id>/layers/<str:dummy>/<int:rowid>/', views.etl_geojson_single_feature, name='etl_geojson_single_feature'),
]