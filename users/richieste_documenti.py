"""Richieste di eliminazione dei documenti (17/12/2026): dopo 24 ore il negozio non elimina più
da solo un documento, ma lo chiede all'Admin con un motivo. Avvisi nella campanella."""
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AuditLog, RichiestaEliminazioneDocumento, User, UserDocument
from .negozio import negozio_attivo_id, opera_per_negozio


def _avvisa(titolo, testo, utente=None, livelli=None):
    try:
        from avvisi.views import crea_avviso
        crea_avviso(titolo, testo, link='/richieste', utente=utente, livelli=livelli)
    except Exception:
        pass  # l'avviso non deve mai bloccare la richiesta


def _riga(r):
    return {'id': r.id, 'documento': r.snap_documento, 'persona': r.snap_persona, 'motivo': r.motivo,
            'richiedente': r.richiedente.email if r.richiedente_id else '', 'stato': r.stato,
            'created_at': r.created_at, 'documento_id': r.documento_id,
            'persona_id': r.documento.user_id if r.documento_id else None}


class ChiediEliminazioneDocumentoView(APIView):
    """POST /docs/<pk>/chiedi-eliminazione/ {motivo} — il negozio chiede all'Admin di eliminarlo."""

    def post(self, request, pk):
        u = request.user
        doc = get_object_or_404(UserDocument.objects.select_related('user'), pk=pk)
        if getattr(u, 'visualizzato_da', None) or u.sola_lettura:
            return Response({'detail': 'Sola lettura.'}, status=403)
        if not (opera_per_negozio(u) and doc.user.store_id and doc.user.store_id == negozio_attivo_id(u)):
            return Response({'detail': 'Puoi chiedere solo per i documenti delle persone del tuo negozio.'}, status=403)
        motivo = (request.data.get('motivo') or '').strip()
        if not motivo:
            return Response({'detail': 'Scrivi il motivo.'}, status=400)
        if doc.richieste_eliminazione.filter(stato='pending').exists():
            return Response({'detail': "C'è già una richiesta in attesa per questo documento."}, status=400)
        r = RichiestaEliminazioneDocumento.objects.create(
            documento=doc, snap_documento=doc.nome_file[:255], snap_persona=doc.user.nome_completo[:200],
            richiedente=u, motivo=motivo[:2000])
        _avvisa('Richiesta di eliminazione documento', f'{doc.user.nome_completo}: "{doc.nome_file}". Motivo: {motivo}',
                livelli=['admin'])
        return Response(_riga(r), status=201)


class RichiesteEliminazioneDocumentiView(APIView):
    """GET /richieste-eliminazione-documenti/ — l'Admin vede quelle in attesa.
    POST /richieste-eliminazione-documenti/<id>/ {azione: approva|rifiuta} — decide."""

    def get(self, request):
        if request.user.livello_accesso != 'admin':
            return Response([])
        qs = RichiestaEliminazioneDocumento.objects.filter(stato='pending').select_related('richiedente', 'documento')
        return Response([_riga(r) for r in qs])

    def post(self, request, pk):
        u = request.user
        if u.livello_accesso != 'admin' or getattr(u, 'visualizzato_da', None):
            return Response({'detail': "Solo l'Admin."}, status=403)
        r = get_object_or_404(RichiestaEliminazioneDocumento, pk=pk, stato='pending')
        azione = request.data.get('azione')
        if azione not in ('approva', 'rifiuta'):
            return Response({'detail': 'Azione non valida.'}, status=400)
        if azione == 'approva' and r.documento_id:
            doc = r.documento
            doc.file.delete(save=False)
            doc.delete()
            r.documento = None
            AuditLog.objects.create(actor=u, azione='elimina', target_tipo='documento', target_id=None,
                                    target_repr=r.snap_persona, dettaglio=f'Documento eliminato su richiesta: {r.snap_documento}')
        r.stato = 'approvata' if azione == 'approva' else 'rifiutata'
        r.processed_by, r.processed_at = u, timezone.now()
        r.save(update_fields=['stato', 'processed_by', 'processed_at', 'documento'])
        if r.richiedente_id:
            esito = 'eliminato' if azione == 'approva' else 'non eliminato (richiesta rifiutata)'
            _avvisa(f'Documento {esito}', f'{r.snap_persona}: "{r.snap_documento}".', utente=r.richiedente)
        return Response(_riga(r))
