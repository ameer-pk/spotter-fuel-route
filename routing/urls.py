from django.urls import path

from . import views

app_name = "routing"

urlpatterns = [
    path("", views.index, name="index"),
    path("api/route/", views.route_api, name="route_api"),
    path("api/health/", views.health, name="health"),
]
