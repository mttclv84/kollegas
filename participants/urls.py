from django.urls import path
from .views import (
    IscrizioneListCreateView, IscrizioneDetailView, ReportView, ReportExcelView, DeleteAssentiView,
    RichiestaCancellazioneListCreateView, RichiestaCancellazioneDetailView, RichiestaCancellazioneVistoView,
)

urlpatterns = [
    path('iscrizioni/', IscrizioneListCreateView.as_view(), name='iscrizione-list'),
    path('iscrizioni/<int:pk>/', IscrizioneDetailView.as_view(), name='iscrizione-detail'),
    path('iscrizioni/assenti/', DeleteAssentiView.as_view(), name='delete-assenti'),
    path('report/', ReportView.as_view(), name='report'),
    path('report/excel/', ReportExcelView.as_view(), name='report-excel'),
    path('richieste-cancellazione/', RichiestaCancellazioneListCreateView.as_view(), name='richieste-list'),
    path('richieste-cancellazione/<int:pk>/', RichiestaCancellazioneDetailView.as_view(), name='richieste-detail'),
    path('richieste-cancellazione/<int:pk>/visto/', RichiestaCancellazioneVistoView.as_view(), name='richieste-visto'),
]
