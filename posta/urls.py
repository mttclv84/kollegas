from django.urls import path

from . import views

urlpatterns = [
    path('posta/opzioni/', views.OpzioniView.as_view()),
    path('posta/persone/', views.CercaPersoneView.as_view()),
    path('posta/destinatari/', views.DestinatariView.as_view()),
    path('posta/anteprima/', views.AnteprimaView.as_view()),
    path('posta/test/', views.TestView.as_view()),
    path('posta/invia/', views.InviaView.as_view()),
    path('posta/invii/', views.InviiView.as_view()),
    path('posta/invii/<int:pk>/', views.InvioDettaglioView.as_view()),
    path('posta/modelli/', views.ModelliView.as_view()),
    path('posta/modelli/<int:pk>/', views.ModelloView.as_view()),
    path('posta/modelli-statici/gwu/', views.ModelliStaticiGWUView.as_view()),
]
