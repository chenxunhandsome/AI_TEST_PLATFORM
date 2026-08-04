from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from backend.feature_flags import (
    component_health_payload,
    qdrant_retrieval_latch_payload,
)


class KnowledgeHealthView(APIView):
    authentication_classes = ()
    permission_classes = (AllowAny,)

    @extend_schema(exclude=True)
    def get(self, request):
        payload = component_health_payload('knowledge', 'knowledge_api')
        payload['secondary_latches'] = qdrant_retrieval_latch_payload()
        response = Response(payload)
        response['Cache-Control'] = 'no-store'
        return response
