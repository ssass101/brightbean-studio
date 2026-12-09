from django.urls import path

from . import views

app_name = "ai_writer"

urlpatterns = [
    path("captions/", views.captions, name="captions"),
    path("brand-voice/", views.brand_voice, name="brand_voice"),
    path("ideas/", views.ideas, name="ideas"),
]
