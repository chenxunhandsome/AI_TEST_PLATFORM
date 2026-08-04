from rest_framework import serializers
from apps.ai_orchestration.legacy_facade import dify_v2_enabled
from .models import AssistantSession, AssistantMessage, DifyConfig, ChatMessage


class DifyConfigSerializer(serializers.ModelSerializer):
    project_uid = serializers.UUIDField(source='project.uid', read_only=True)
    secret_ref_uid = serializers.UUIDField(source='secret_ref.uid', read_only=True)

    class Meta:
        model = DifyConfig
        fields = [
            'id', 'api_url', 'api_key', 'is_active', 'project_uid',
            'secret_ref_uid', 'created_at', 'updated_at',
        ]
        extra_kwargs = {
            'api_key': {'write_only': True}  # Don't expose API key in responses
        }

    def get_fields(self):
        fields = super().get_fields()
        if dify_v2_enabled():
            fields.pop('api_url', None)
        return fields

    def validate(self, attrs):
        if dify_v2_enabled():
            legacy_fields = {'api_url', 'api_key'}
            if self.instance is None or legacy_fields.intersection(attrs):
                raise serializers.ValidationError({
                    'code': 'configuration_invalid',
                    'detail': 'Reference-only Dify configuration is required.',
                })
        return super().validate(attrs)


class ChatMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChatMessage
        fields = ['id', 'role', 'content', 'conversation_id', 'message_id', 'created_at']
        read_only_fields = ['conversation_id', 'message_id', 'created_at']


class AssistantMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssistantMessage
        fields = ['id', 'message_type', 'content', 'created_at']


class AssistantSessionSerializer(serializers.ModelSerializer):
    messages = AssistantMessageSerializer(many=True, read_only=True)
    chat_messages = ChatMessageSerializer(many=True, read_only=True)
    
    class Meta:
        model = AssistantSession
        fields = ['id', 'session_id', 'conversation_id', 'title', 'created_at', 'updated_at', 'messages', 'chat_messages']


class AssistantSessionCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssistantSession
        fields = ['session_id', 'title']
    
    def create(self, validated_data):
        validated_data['user'] = self.context['request'].user
        return super().create(validated_data)
