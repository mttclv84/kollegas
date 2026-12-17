"""API della campanella."""
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from users.models import User

from .models import Avviso, AvvisoVisto


def crea_avviso(titolo, testo='', link='', utente=None, livelli=None, importante=False, autore=None, scade_il=None):
    """Per gli automatismi futuri: un avviso a una persona o a dei livelli."""
    return Avviso.objects.create(titolo=titolo[:150], testo=testo, link=link[:300], utente=utente,
                                 livelli=list(livelli or []), importante=importante, creato_da=autore, scade_il=scade_il)


def avvisi_di(user):
    oggi = timezone.localdate()
    qs = Avviso.objects.filter(attivo=True).filter(Q(scade_il__isnull=True) | Q(scade_il__gte=oggi))
    qs = qs.filter(Q(utente=user) | Q(utente__isnull=True))
    # livelli vuoto = tutti; il filtro sul JSON si fa in Python (pochi avvisi, compatibile con SQLite).
    return [a for a in qs if a.utente_id or not a.livelli or user.livello_accesso in a.livelli]


def _riga(a, visti):
    return {'id': a.id, 'titolo': a.titolo, 'testo': a.testo, 'link': a.link, 'importante': a.importante,
            'creato_il': a.creato_il, 'visto': a.id in visti, 'personale': bool(a.utente_id), 'livelli': a.livelli}


class AvvisiView(APIView):
    """GET /avvisi/ — i miei avvisi (i più recenti, max 30) e quanti sono da vedere.
    POST /avvisi/ — l'Admin crea un avviso {titolo, testo?, link?, livelli?, importante?, scade_il?}."""

    def get(self, request):
        lista = avvisi_di(request.user)[:30]
        visti = set(AvvisoVisto.objects.filter(utente=request.user, avviso__in=lista).values_list('avviso_id', flat=True))
        righe = [_riga(a, visti) for a in lista]
        admin = request.user.livello_accesso == 'admin' and not getattr(request.user, 'visualizzato_da', None)
        inviati = []
        if admin:  # gli avvisi personali mandati ad altri: l'Admin li vede (e li può togliere) qui
            qs = (Avviso.objects.filter(attivo=True, utente__isnull=False).exclude(utente=request.user)
                  .select_related('utente').order_by('-creato_il')[:20])
            letti = set(AvvisoVisto.objects.filter(avviso__in=qs).values_list('avviso_id', flat=True))
            inviati = [{**_riga(a, set()), 'destinatario': f'{a.utente.cognome} {a.utente.nome}',
                        'letto': a.id in letti} for a in qs]
        return Response({'da_vedere': sum(1 for r in righe if not r['visto']), 'avvisi': righe,
                         'puo_creare': admin, 'inviati': inviati})

    def post(self, request):
        if request.user.livello_accesso != 'admin' or getattr(request.user, 'visualizzato_da', None):
            return Response({'detail': "Solo l'Admin crea gli avvisi."}, status=403)
        titolo = (request.data.get('titolo') or '').strip()
        if not titolo:
            return Response({'detail': 'Il titolo è obbligatorio.'}, status=400)
        livelli = [l for l in (request.data.get('livelli') or []) if l in dict(User.LIVELLO_CHOICES)]
        utente = None
        if request.data.get('utente'):
            utente = User.objects.filter(pk=request.data.get('utente'), is_active=True).first()
            if not utente:
                return Response({'detail': 'Persona non trovata o non attiva.'}, status=400)
            livelli = []
        a = crea_avviso(titolo, (request.data.get('testo') or '').strip(), (request.data.get('link') or '').strip(),
                        utente=utente, livelli=livelli, importante=bool(request.data.get('importante')), autore=request.user,
                        scade_il=request.data.get('scade_il') or None)
        return Response(_riga(a, set()), status=201)


class AvvisiVistiView(APIView):
    """POST /avvisi/visti/ — aperta la campanella: gli avvisi mostrati risultano visti (il bannerino si spegne)."""

    def post(self, request):
        if getattr(request.user, 'visualizzato_da', None):
            return Response({'segnati': 0})  # "Visualizza come": non tocca lo stato della persona
        ids = {a.id for a in avvisi_di(request.user)}
        gia = set(AvvisoVisto.objects.filter(utente=request.user, avviso_id__in=ids).values_list('avviso_id', flat=True))
        AvvisoVisto.objects.bulk_create([AvvisoVisto(avviso_id=i, utente=request.user) for i in ids - gia], ignore_conflicts=True)
        return Response({'segnati': len(ids - gia)})


class AvvisoView(APIView):
    """DELETE /avvisi/<id>/ — l'Admin toglie un avviso."""

    def delete(self, request, pk):
        if request.user.livello_accesso != 'admin' or getattr(request.user, 'visualizzato_da', None):
            return Response({'detail': "Solo l'Admin."}, status=403)
        a = get_object_or_404(Avviso, pk=pk)
        a.attivo = False
        a.save(update_fields=['attivo'])
        return Response(status=204)


class AvvisiPersoneView(APIView):
    """GET /avvisi/persone/?q= — l'Admin cerca a chi mandare un avviso personale (persone attive, max 10)."""

    def get(self, request):
        if request.user.livello_accesso != 'admin' or getattr(request.user, 'visualizzato_da', None):
            return Response({'detail': "Solo l'Admin."}, status=403)
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response([])
        qs = User.objects.filter(is_active=True)
        for parola in q.split():
            qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola) | Q(email__icontains=parola))
        qs = qs.select_related('store').order_by('cognome', 'nome')[:10]
        return Response([{'id': u.id, 'nome': f'{u.cognome} {u.nome}', 'email': u.email,
                          'negozio': u.store.nome if u.store_id else ''} for u in qs])
