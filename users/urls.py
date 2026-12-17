from django.urls import path

from . import retail_assistant, variazioni
from .foto import FotoUtenteView
from .richieste_documenti import ChiediEliminazioneDocumentoView, RichiesteEliminazioneDocumentiView
from .audit import AdozioneView, RegistraDownloadView
from .views import (
    MeView, UserListCreateView, UserDetailView, DisattivatIListView, CercaDisattivatiView,
    RoleListCreateView, RoleDetailView, PercorsoCrescitaListCreateView, PercorsoCrescitaDeleteView,
    DevelopmentSearchView, UserDevelopmentDetailView, AuditLogListView,
    UserDocListCreateView, UserDocDetailView,
    StatsView, StatsExportView,
    RichiestaCreazionoProfiloListCreateView, RichiestaCreazionoProfiloDetailView,
    RichiestaEliminazioneProfiloListCreateView, RichiestaEliminazioneProfiloDetailView,
    AccountBadgeView, NextMatricolaView, VisualizzaComeView,
    RichiesteResetPasswordView, RichiestaResetPasswordDetailView, UserResetPasswordView,
)

urlpatterns = [
    path('me/', MeView.as_view(), name='me'),
    path('users/', UserListCreateView.as_view(), name='user-list'),
    path('retail-assistant/', retail_assistant.RetailAssistantView.as_view()),
    path('retail-assistant/importa/', retail_assistant.ImportaRetailAssistantView.as_view()),
    path('retail-assistant/<int:pk>/stato/', retail_assistant.StatoRetailAssistantView.as_view()),
    path('retail-assistant/<int:pk>/', retail_assistant.RetailAssistantDetailView.as_view()),
    path('retail-assistant/<int:pk>/trasferisci/', retail_assistant.TrasferisciRetailAssistantView.as_view()),
    path('users/disattivati/', DisattivatIListView.as_view(), name='user-disattivati'),
    path('users/cerca-disattivati/', CercaDisattivatiView.as_view(), name='user-cerca-disattivati'),
    path('users/<int:pk>/foto/', FotoUtenteView.as_view(), name='user-foto'),
    path('docs/<int:pk>/chiedi-eliminazione/', ChiediEliminazioneDocumentoView.as_view(), name='doc-chiedi-eliminazione'),
    path('richieste-eliminazione-documenti/', RichiesteEliminazioneDocumentiView.as_view(), name='richieste-elim-doc'),
    path('richieste-eliminazione-documenti/<int:pk>/', RichiesteEliminazioneDocumentiView.as_view(), name='richiesta-elim-doc'),
    path('users/search/', DevelopmentSearchView.as_view(), name='user-search'),
    path('users/audit/', AuditLogListView.as_view(), name='audit-log'),
    path('users/audit/adozione/', AdozioneView.as_view(), name='audit-adozione'),
    path('users/audit/download/', RegistraDownloadView.as_view(), name='audit-download'),
    path('users/<int:pk>/', UserDetailView.as_view(), name='user-detail'),
    path('users/<int:pk>/visualizza-come/', VisualizzaComeView.as_view(), name='visualizza-come'),
    path('users/<int:pk>/reset-password/', UserResetPasswordView.as_view(), name='user-reset-password'),
    path('richieste-reset-password/', RichiesteResetPasswordView.as_view(), name='richieste-reset-password'),
    path('richieste-reset-password/<int:pk>/', RichiestaResetPasswordDetailView.as_view(), name='richiesta-reset-password'),
    path('users/<int:pk>/development/', UserDevelopmentDetailView.as_view(), name='user-development'),
    path('users/<int:user_id>/percorso/', PercorsoCrescitaListCreateView.as_view(), name='percorso-crescita'),
    path('percorso/<int:pk>/', PercorsoCrescitaDeleteView.as_view(), name='percorso-delete'),
    path('ruoli/', RoleListCreateView.as_view(), name='role-list'),
    path('ruoli/<int:pk>/', RoleDetailView.as_view(), name='role-detail'),
    path('users/<int:user_id>/docs/', UserDocListCreateView.as_view(), name='user-docs'),
    path('docs/<int:pk>/', UserDocDetailView.as_view(), name='doc-detail'),
    path('stats/', StatsView.as_view(), name='stats'),
    path('stats/export/', StatsExportView.as_view(), name='stats-export'),
    path('users/next-matricola/', NextMatricolaView.as_view(), name='next-matricola'),
    path('richieste-creazione/', RichiestaCreazionoProfiloListCreateView.as_view(), name='richieste-creazione'),
    path('richieste-creazione/<int:pk>/', RichiestaCreazionoProfiloDetailView.as_view(), name='richiesta-creazione-detail'),
    path('richieste-eliminazione/', RichiestaEliminazioneProfiloListCreateView.as_view(), name='richieste-eliminazione'),
    path('richieste-eliminazione/<int:pk>/', RichiestaEliminazioneProfiloDetailView.as_view(), name='richiesta-eliminazione-detail'),
    path('account-badge/', AccountBadgeView.as_view(), name='account-badge'),
    path('variazioni-mensili/anteprima/', variazioni.AnteprimaVariazioniView.as_view()),
    path('variazioni-mensili/applica/', variazioni.ApplicaVariazioniView.as_view()),
]
