from django.urls import path

from . import valutazioni, views

urlpatterns = [
    path('gwu/accesso/', views.AccessoView.as_view()),
    path('gwu/fasi/', views.FasiView.as_view()),
    path('gwu/percorsi/', views.PercorsoListCreateView.as_view()),
    path('gwu/percorsi/excel/', views.PercorsiExcelView.as_view()),
    path('gwu/percorsi/<int:pk>/', views.PercorsoDetailView.as_view()),
    path('gwu/percorsi/<int:pk>/crescita/', views.CrescitaView.as_view()),
    path('gwu/feedback/', views.FeedbackView.as_view()),
    path('gwu/feedback/excel/', views.FeedbackExcelView.as_view()),
    path('gwu/destinazioni/', views.DestinazioniView.as_view()),
    path('gwu/destinazioni/<int:pk>/', views.DestinazioneDetailView.as_view()),
    path('gwu/destinazioni/blocca/', views.SalvaBloccaView.as_view()),
    path('gwu/destinazioni/sblocco/', views.RichiestaSbloccoView.as_view()),
    path('gwu/destinazioni/sblocca/', views.SbloccaView.as_view()),
    path('gwu/destinazioni/comunicazione/', views.ComunicazioneView.as_view()),
    path('gwu/sblocchi/', views.SblocchiView.as_view()),
    path('gwu/sblocchi/<int:pk>/', views.SblocchiView.as_view()),
    path('gwu/persone/', views.PersoneView.as_view()),
    path('gwu/configurazione/', views.ConfigurazioneView.as_view()),
    path('gwu/accessi/', views.AccessiView.as_view()),
    path('gwu/analytics/', views.AnalyticsView.as_view()),
    path('gwu/analytics/accessi/', views.AccessiAnalyticsView.as_view()),
    path('gwu/accessi/<int:pk>/', views.AccessoUtenteView.as_view()),
    path('gwu/valutazioni/', valutazioni.ValutazioniView.as_view()),
    path('gwu/valutazioni/<int:pk>/valuta/', valutazioni.ValutaView.as_view()),
    path('gwu/valutazioni/<int:pk>/sblocco/', valutazioni.SbloccoValutazioneView.as_view()),
]
