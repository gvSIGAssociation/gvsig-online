# -*- coding: utf-8 -*-
from django.urls import path

from . import api

urlpatterns = [
    path('formatconverter/api/v1/uploads/', api.UploadView.as_view(), name='formatconverter_upload'),
    path('formatconverter/api/v1/uploads/<str:upload_id>/', api.UploadDetailView.as_view(), name='formatconverter_upload_detail'),
    path('formatconverter/api/v1/uploads/<str:upload_id>/preview/', api.UploadPreviewView.as_view(), name='formatconverter_upload_preview'),
    path('formatconverter/api/v1/uploads/<str:upload_id>/data/', api.UploadDataView.as_view(), name='formatconverter_upload_data'),
    path('formatconverter/api/v1/uploads/<str:upload_id>/convert/', api.UploadConvertView.as_view(), name='formatconverter_upload_convert'),
]
