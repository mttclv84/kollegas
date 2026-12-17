from django.urls import path

from . import views

urlpatterns = [
    path('avvisi/', views.AvvisiView.as_view()),
    path('avvisi/visti/', views.AvvisiVistiView.as_view()),
    path('avvisi/persone/', views.AvvisiPersoneView.as_view()),
    path('avvisi/<int:pk>/', views.AvvisoView.as_view()),
]
