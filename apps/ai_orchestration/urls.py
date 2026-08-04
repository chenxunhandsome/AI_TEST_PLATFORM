from django.urls import path

from .views import AIOrchestrationHealthView


app_name = 'ai_orchestration'

urlpatterns = [
    path('health/', AIOrchestrationHealthView.as_view(), name='health'),
]
