from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from backend.feature_flags import component_health_payload


class AIOrchestrationHealthView(APIView):
    authentication_classes = ()
    permission_classes = (AllowAny,)

    @extend_schema(exclude=True)
    def get(self, request):
        response = Response(component_health_payload('ai_orchestration', 'ai_orchestration'))
        response['Cache-Control'] = 'no-store'
        return response
