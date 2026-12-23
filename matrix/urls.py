from django.urls import path

from . import views

urlpatterns = [
    path('matrix/accesso/', views.AccessoView.as_view()),
    path('matrix/dati/', views.DatiView.as_view()),
    path('matrix/recap/excel/', views.RecapExcelView.as_view()),
    path('matrix/ideale/<int:pk>/', views.IdealeView.as_view()),
    path('matrix/simulazioni/', views.SimulazioniView.as_view()),
    path('matrix/simulazioni/<int:pk>/', views.SimulazioneView.as_view()),
    path('matrix/proposte/', views.ProposteView.as_view()),
    path('matrix/spostamenti/<int:pk>/', views.SpostamentoView.as_view()),
    path('matrix/spostamenti/<int:pk>/comunicazione/', views.ComunicazioneSpostamentoView.as_view()),
    path('matrix/compleanno/<int:pk>/', views.CompleannoView.as_view()),
    path('matrix/accessi/', views.AccessiView.as_view()),
    path('matrix/mapping-previsionale/<int:store_id>/', views.MappingPrevisionaleView.as_view()),
    path('matrix/accessi-previsionale/', views.AccessiPrevisionaleView.as_view()),
]
