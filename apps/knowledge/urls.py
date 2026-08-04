from django.urls import path

from .api.views import (
    ArtifactRevisionDetailView,
    ArtifactRevisionListView,
    IngestionJobDetailView,
    KnowledgeArtifactListView,
    KnowledgeChunkDetailView,
    KnowledgeUploadView,
    KnowledgeVectorSearchView,
)
from .views import KnowledgeHealthView


app_name = 'knowledge'

urlpatterns = [
    path('health/', KnowledgeHealthView.as_view(), name='health'),
    path('search/', KnowledgeVectorSearchView.as_view(), name='vector-search'),
    path('uploads/', KnowledgeUploadView.as_view(), name='upload'),
    path(
        'sync-jobs/<uuid:uid>/',
        IngestionJobDetailView.as_view(),
        name='sync-job-detail',
    ),
    path('artifacts/', KnowledgeArtifactListView.as_view(), name='artifact-list'),
    path(
        'artifacts/<uuid:artifact_uid>/revisions/',
        ArtifactRevisionListView.as_view(),
        name='artifact-revisions',
    ),
    path(
        'revisions/<uuid:uid>/',
        ArtifactRevisionDetailView.as_view(),
        name='revision-detail',
    ),
    path(
        'chunks/<str:uid>/',
        KnowledgeChunkDetailView.as_view(),
        name='chunk-detail',
    ),
]
