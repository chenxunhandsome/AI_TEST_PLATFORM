from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from .models import DifyConfig
from .serializers import DifyConfigSerializer
import requests
from apps.ai_orchestration.contracts import AIErrorCode
from apps.ai_orchestration.legacy_facade import (
    LegacyFacadeError,
    dify_v2_enabled,
    dispatch_dify,
    safe_connection_payload,
)


class DifyConfigViewSet(viewsets.ModelViewSet):
    """Dify配置管理ViewSet"""
    queryset = DifyConfig.objects.all()
    serializer_class = DifyConfigSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        if dify_v2_enabled():
            queryset = queryset.defer('api_key', 'api_url')
        return queryset
    
    def list(self, request):
        """获取激活的配置"""
        active_config = self.get_queryset().filter(is_active=True).first()
        if active_config:
            serializer = self.get_serializer(active_config)
            return Response(serializer.data)
        return Response({'message': '未找到激活的配置'}, status=status.HTTP_404_NOT_FOUND)
    
    def create(self, request):
        """创建新配置"""
        # 如果设置为激活，先将其他配置设为不激活
        if request.data.get('is_active', True):
            DifyConfig.objects.update(is_active=False)
        
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    
    def update(self, request, pk=None, partial=False):
        """更新配置"""
        instance = self.get_object()
        
        # 如果设置为激活，先将其他配置设为不激活
        if request.data.get('is_active', False):
            DifyConfig.objects.exclude(pk=pk).update(is_active=False)
        
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
    
    def partial_update(self, request, pk=None):
        """部分更新配置"""
        return self.update(request, pk=pk, partial=True)
    
    @action(detail=False, methods=['post'])
    def test_connection(self, request):
        """测试Dify API连接"""
        if dify_v2_enabled():
            config_id = request.data.get('config_id')
            if not config_id:
                return Response(safe_connection_payload(
                    capability='chat_messages', status='unavailable',
                    code=AIErrorCode.INVALID_REQUEST.value,
                ), status=status.HTTP_400_BAD_REQUEST)
            try:
                config = self.get_queryset().get(pk=config_id)
                dispatch = dispatch_dify(
                    operation='connection_test',
                    config=config,
                    actor=request.user,
                    payload={'capability': 'chat_messages'},
                )
                result = dispatch.result
                return Response(safe_connection_payload(
                    capability='chat_messages', status=result.status,
                    code=result.code, trace_uid=result.trace_uid,
                ))
            except DifyConfig.DoesNotExist:
                return Response(safe_connection_payload(
                    capability='chat_messages', status='unavailable',
                    code=AIErrorCode.CONFIGURATION_INVALID.value,
                ), status=status.HTTP_404_NOT_FOUND)
            except LegacyFacadeError as exc:
                return Response(
                    safe_connection_payload(
                        capability='chat_messages', status='unavailable',
                        code=exc.code.value,
                    ),
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

        api_url = request.data.get('api_url')
        api_key = request.data.get('api_key')
        
        if not api_url or not api_key:
            return Response(
                {'error': 'API URL和API Key都是必填项'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            # 发送测试请求到Dify API
            headers = {
                'Authorization': f'Bearer {api_key}',
                'Content-Type': 'application/json'
            }
            
            # 使用一个简单的测试消息
            test_data = {
                'inputs': {},
                'query': 'test',
                'user': 'test_user'
            }
            
            # 去除URL末尾的斜杠
            api_url = api_url.rstrip('/')
            
            response = requests.post(
                f'{api_url}/chat-messages',
                headers=headers,
                json=test_data,
                timeout=30
            )
            
            if response.status_code == 200:
                return Response(safe_connection_payload(
                    capability='chat_messages', status='available',
                    code='connection_succeeded',
                ))
            else:
                return Response(safe_connection_payload(
                    capability='chat_messages', status='unavailable',
                    code=AIErrorCode.PROVIDER_UNAVAILABLE.value,
                ), status=status.HTTP_400_BAD_REQUEST)
                
        except requests.exceptions.Timeout:
            return Response(safe_connection_payload(
                capability='chat_messages', status='unavailable',
                code=AIErrorCode.PROVIDER_TIMEOUT_UNKNOWN.value,
            ), status=status.HTTP_408_REQUEST_TIMEOUT)
        except requests.exceptions.RequestException:
            return Response(safe_connection_payload(
                capability='chat_messages', status='unavailable',
                code=AIErrorCode.PROVIDER_CONNECT_FAILED.value,
            ), status=status.HTTP_400_BAD_REQUEST)
