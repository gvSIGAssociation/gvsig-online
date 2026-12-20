from django.urls import path
from gvsigol_core import views as core_views
from gvsigol_core import views_docs
from gvsigol_core import views_whats_new
from gvsigol_core.format_conversion import api as format_conversion_api

urlpatterns = [
    # Conversión de formatos (pública): descarga de capas temporales del visor y app de conversión
    path('api/v1/format_conversion/formats/', format_conversion_api.FormatsView.as_view(), name='format_conversion_formats'),
    path('api/v1/format_conversion/convert/', format_conversion_api.ConvertView.as_view(), name='format_conversion_convert'),
    path('api/v1/format_conversion/results/<str:upload_id>/convert/', format_conversion_api.ResultConvertView.as_view(), name='format_conversion_result_convert'),
    path('api/v1/format_conversion/jobs/<str:job_id>/', format_conversion_api.JobView.as_view(), name='format_conversion_job'),
    path('api/v1/format_conversion/jobs/<str:job_id>/download/', format_conversion_api.JobDownloadView.as_view(), name='format_conversion_job_download'),
    # Novedades de la versión (whats_new): ventana de la administración y del visor
    path('api/v1/whats_new/', views_whats_new.WhatsNewView.as_view(), name='whats_new'),
    path('api/v1/whats_new/seen/', views_whats_new.WhatsNewSeenView.as_view(), name='whats_new_seen'),
    path('api/v1/whats_new/admin/', views_whats_new.WhatsNewAdminView.as_view(), name='whats_new_admin'),
    path('whats_new/_files/<path:path>', views_whats_new.whats_new_file, name='whats_new_file'),
    path('whats_new/manage/', views_whats_new.whats_new_manage, name='whats_new_manage'),
    path('documentation/whats_new/', views_whats_new.whats_new_history, name='whats_new_history'),
    path('', core_views.home, name='home'),
    path('project_list/', core_views.project_list, name='project_list'),
    path('project_add/', core_views.project_add, name='project_add'),
    path('project_delete/<int:pid>/', core_views.project_delete, name='project_delete'),
    path('project_update/<int:pid>/', core_views.project_update, name='project_update'),
    path('load/<project_name>/', core_views.load, name='load'),
    path('load_project/<project_name>/', core_views.load_project, name='load_project'),
    path('load_public_project/<project_name>/', core_views.load_public_project, name='load_public_project'),
    path('project_get_conf/', core_views.project_get_conf, name='project_get_conf'),
    path('toc_update/<int:pid>/', core_views.toc_update, name='toc_update'),
    path('export/<int:pid>/', core_views.export, name='export'),
    path('ogc_services/', core_views.ogc_services, name='ogc_services'),
    path('public_layers/', core_views.public_layers, name='public_layers'),
    path('select_public_project/', core_views.select_public_project, name='select_public_project'),
    path('select_public_mobile_project/', core_views.select_public_mobile_project, name='select_public_mobile_project'),
    path('documentation/', core_views.documentation, name='documentation'),
    path('documentation/faq/', views_docs.documentation_faq, name='documentation_faq'),
    # Dirección de comentarios para la SPA. «_feedback» no puede ser el nombre de una app
    path('documentation/_feedback/', views_docs.documentation_feedback_info, name='documentation_feedback_info'),
    # Manuales en Markdown de cada app (<paquete>/docs/): recursos, manual y página
    path('documentation/<str:app>/_files/<path:path>', views_docs.documentation_file, name='documentation_file'),
    # PDF de las tarjetas del docs.yml de una app. Antes que el manual: «_cards» no puede ser su nombre
    path('documentation/<str:app>/_cards/<slug:card>/', views_docs.documentation_card_file, name='documentation_card_file'),
    path('documentation/<str:app>/<slug:manual>/', views_docs.documentation_manual, name='documentation_manual'),
    # Antes que la página: «_pdf» no puede ser el nombre de una página (empiezan por letra o número)
    path('documentation/<str:app>/<slug:manual>/_pdf/', views_docs.documentation_pdf, name='documentation_pdf'),
    path('documentation/<str:app>/<slug:manual>/<slug:page>/', views_docs.documentation_page, name='documentation_page'),
    path('blank_page/', core_views.blank_page, name='blank_page'),
    path('portable_project_load/<project_name>/', core_views.portable_project_load, name='portable_project_load'),
    path('save_shared_view/', core_views.save_shared_view, name='save_shared_view'),
    path('create_shared_view/', core_views.create_shared_view, name='create_shared_view'),
    path('load_shared_view/<view_name>/', core_views.load_shared_view, name='load_shared_view'),
    path('shared_view_list/', core_views.shared_view_list, name='shared_view_list'),
    path('shared_view_delete/<int:svid>/', core_views.shared_view_delete, name='shared_view_delete'),
    path('not_found_sharedview/', core_views.not_found_sharedview, name='not_found_sharedview'),
    # keep compatibility with old project URLs:
    path('public_project_load/<project_name>/', core_views.load_public_project, name='public_project_load'),
    path('project_load/<project_name>/', core_views.load_project, name='project_load'),
    path('project_clone/<int:pid>/', core_views.project_clone, name='project_clone'),
    path('project_package_export_preflight/<int:pid>/', core_views.project_package_export_preflight, name='project_package_export_preflight'),
    path('project_package_export/<int:pid>/', core_views.project_package_export, name='project_package_export'),
    path('project_package_import/', core_views.project_package_import, name='project_package_import'),
    path('project_package_import_wizard/<uuid:job_id>/', core_views.project_package_import_wizard, name='project_package_import_wizard'),
    path('project_package_import_result/<uuid:job_id>/', core_views.project_package_import_result, name='project_package_import_result'),
    path('project_package_import_result/<uuid:job_id>/report.csv', core_views.project_package_import_report_csv, name='project_package_import_report_csv'),
    path('project_package_export_result/<int:log_id>/', core_views.project_package_export_result, name='project_package_export_result'),
    path('project_package_export_job/<uuid:job_id>/status/', core_views.export_job_status, name='export_job_status'),
    path('project_package_export_job/<uuid:job_id>/status.json', core_views.export_job_status_json, name='export_job_status_json'),
    path('project_package_export_job/<uuid:job_id>/download/', core_views.export_job_download, name='export_job_download'),
    path('project_package_import/<uuid:job_id>/status/', core_views.import_job_status, name='import_job_status'),
    path('project_package_import/<uuid:job_id>/status.json', core_views.import_job_status_json, name='import_job_status_json'),
    path('project_package_job/<str:job_type>/<uuid:job_id>/cancel/', core_views.cancel_package_job, name='cancel_package_job'),
    path('project_package_activity_log/', core_views.project_package_activity_log, name='project_package_activity_log'),
    path('project_package_activity_log/inprogress.json', core_views.activity_log_inprogress_json, name='activity_log_inprogress_json'),
    path('project_package_activity_log/clear_failed/', core_views.project_package_activity_clear_failed, name='project_package_activity_clear_failed'),
    path('project_permissions_to_layers/<int:pid>/', core_views.project_permissions_to_layer, name='project_permissions_to_layers'),
    path('extend_permissions_to_layer/', core_views.extend_permissions_to_layer, name='extend_permissions_to_layer'),

    path('application_list/', core_views.application_list, name='application_list'),
    path('application_add/', core_views.application_add, name='application_add'),
    path('application_delete/<int:appid>/', core_views.application_delete, name='application_delete'),
    path('application_update/<int:appid>/', core_views.application_update, name='application_update'),

    path('home_order_get/',  core_views.home_order_get,  name='home_order_get'),
    path('home_order_save/', core_views.home_order_save, name='home_order_save'),
    path('home_hidden_items/', core_views.home_hidden_items, name='home_hidden_items'),
]