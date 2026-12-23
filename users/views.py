from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework.permissions import AllowAny
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from datetime import timedelta

from django.utils import timezone
from .accesso import (
    LIVELLI_NON_VISUALIZZABILI, LIVELLI_SENZA_ACCESSO, token_visualizza_come, genera_password_temporanea, password_comune, password_non_ammessa, revoca_sessioni,
)
from .models import RichiestaEliminazioneDocumento
from .models import (
    Role, PercorsoCrescita, AuditLog, UserDocument, RichiestaCreazioneProfilo, RichiestaEliminazioneProfilo,
    RichiestaResetPassword,
)
from participants.models import Iscrizione
from .serializers import (
    CustomTokenObtainPairSerializer, UserListSerializer,
    UserDetailSerializer, RoleSerializer, PercorsoCrescitaSerializer,
    AuditLogSerializer, RichiestaCreazionoProfiloSerializer,
    RichiestaEliminazioneProfiloSerializer, RichiestaResetPasswordSerializer, dati_utente_login,
)
from .negozio import e_profilo_del_negozio, negozio_attivo_id, opera_per_negozio
from .permissions import IsAdmin, IsAdminOrHO, IsAdminOrHOOrArea, CanManageUsers, IsAdminEHS, IsAdminOrHOEHS, IsAdminOrHOOrAreaEHS


TIPO_LABEL_AUDIT = {
    'promozione': 'Promozione',
    'trasferimento': 'Trasferimento',
    'cambio_ruolo': 'Cambio Ruolo',
    'nota': 'Nota',
}


def log_audit(actor, azione, target_tipo, target_obj, dettaglio=''):
    try:
        AuditLog.objects.create(
            actor=actor,
            azione=azione,
            target_tipo=target_tipo,
            target_id=target_obj.pk if target_obj else None,
            target_repr=str(target_obj) if target_obj else '',
            dettaglio=dettaglio,
        )
    except Exception:
        pass

User = get_user_model()

# Profili che un HO non può modificare né disattivare (es. declassare l'Admin a Base).
# HO crea, modifica e disattiva solo i profili Base; tutti gli altri solo l'Admin.
LIVELLI_GESTITI_DA_HO = ('base',)


class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer


class VisualizzaComeView(APIView):
    """POST /users/<id>/visualizza-come/ — solo Admin: apre una sessione in sola lettura per vedere
    Kollegas esattamente come lo vede quella persona (menu, pagine, dati). Resta nell'Audit Log."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if request.user.livello_accesso != 'admin' or getattr(request.user, 'visualizzato_da', None):
            return Response({'detail': "Solo l'Admin può visualizzare Kollegas come un altro profilo."},
                            status=status.HTTP_403_FORBIDDEN)
        persona = get_object_or_404(User, pk=pk)
        if not persona.is_active or persona.livello_accesso in LIVELLI_NON_VISUALIZZABILI:
            return Response({'detail': 'Si può visualizzare solo un profilo attivo che non sia Admin.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if persona.livello_accesso in LIVELLI_SENZA_ACCESSO:
            return Response({'detail': "Questo profilo non ha accesso a Kollegas: non c'è niente da visualizzare."},
                            status=status.HTTP_400_BAD_REQUEST)
        refresh = token_visualizza_come(request.user, persona)
        dati = dati_utente_login(persona)
        dati.update({'deve_cambiare_password': False, 'password_scadenza': None,
                     'visualizza_come': {'admin_id': request.user.id, 'admin_nome': request.user.nome_completo}})
        AuditLog.objects.create(actor=request.user, azione='accesso', target_tipo='Visualizza come',
                                target_id=persona.id, target_repr=persona.nome_completo,
                                dettaglio=f'Visualizza come {persona.nome_completo} ({persona.get_livello_accesso_display()}), sola lettura')
        return Response({'access': str(refresh.access_token), 'refresh': str(refresh), 'user': dati})


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            refresh_token = request.data['refresh']
            token = RefreshToken(refresh_token)
            token.blacklist()
            return Response({'detail': 'Logout effettuato.'})
        except Exception:
            return Response({'detail': 'Token non valido.'}, status=status.HTTP_400_BAD_REQUEST)


class CambiaPasswordView(APIView):
    """POST /auth/cambia-password/ — l'utente sceglie la propria password. Chiude le altre
    sessioni aperte e restituisce nuovi token per quella in corso."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        if user.sola_lettura:
            return Response({'detail': 'Profilo in sola lettura: operazione non consentita.'}, status=403)
        attuale = request.data.get('password_attuale') or ''
        nuova = request.data.get('nuova_password') or ''
        if not user.check_password(attuale):
            return Response({'detail': 'La password attuale non è corretta.'}, status=400)
        if nuova == attuale or password_non_ammessa(nuova):
            return Response({'detail': 'Scegli una password diversa da quella attuale e da quella comune.'}, status=400)
        try:
            validate_password(nuova, user)
        except DjangoValidationError as e:
            return Response({'detail': ' '.join(e.messages)}, status=400)
        with transaction.atomic():
            user.imposta_password_personale(nuova)
            user.save()
            revoca_sessioni(user)
            RichiestaResetPassword.objects.filter(user=user, stato='pending').update(
                stato='completata', processed_at=timezone.now())
        log_audit(user, 'modifica', 'utente', user, 'Password cambiata dall\'utente')
        token = CustomTokenObtainPairSerializer.get_token(user)
        return Response({'access': str(token.access_token), 'refresh': str(token), 'user': dati_utente_login(user)})


# Reset password dal P&C BP (23/12/2026): le richieste dei profili Store e P&C di un negozio che ha un
# P&C BP assegnato arrivano anche a lui (campanella), che fa il reset al posto dell'Admin. Gli altri: solo Admin.
LIVELLI_RESET_DAL_BP = ('store', 'pc')
MSG_RESET_BP = ('Richiesta inviata. Informa il tuo Store P&C BP di visualizzare le notifiche dal proprio '
                'account Kollegas.')


def bp_del_negozio(user):
    if user.livello_accesso not in LIVELLI_RESET_DAL_BP or not user.store_id:
        return User.objects.none()
    return User.objects.filter(livello_accesso='pcbp', is_active=True, negozi_gestiti=user.store_id).distinct()


def richieste_reset_visibili(user):
    qs = RichiestaResetPassword.objects.filter(stato='pending').select_related('user', 'user__store')
    if user.livello_accesso == 'admin':
        return qs
    if user.livello_accesso == 'pcbp' and not getattr(user, 'visualizzato_da', None):
        return qs.filter(user__livello_accesso__in=LIVELLI_RESET_DAL_BP,
                         user__store__in=user.negozi_gestiti.all()).distinct()
    return qs.none()


def _link_avviso_reset(richiesta):
    return f'/richieste-password?r={richiesta.id}'


class RichiediResetPasswordView(APIView):
    """POST /auth/richiedi-reset/ {email} — pubblica. La richiesta arriva all'Admin e, per i profili di un
    negozio con un P&C BP, anche al BP (avviso in campanella): solo in quel caso la risposta lo dice ({bp: true})."""
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        from avvisi.views import crea_avviso
        email = str(request.data.get('email') or '').strip()
        user = User.objects.filter(email__iexact=email, is_active=True, sola_lettura=False).exclude(
            livello_accesso__in=LIVELLI_SENZA_ACCESSO).select_related('store').first() if email else None
        if user:
            richiesta, nuova = RichiestaResetPassword.objects.get_or_create(user=user, stato='pending')
            bps = list(bp_del_negozio(user))
            if bps:
                if nuova:
                    negozio = user.store.nome if user.store_id else ''
                    for bp in bps:
                        crea_avviso(f'Reset password richiesto: {negozio or user.email}',
                                    f'Il profilo {user.email} ({negozio}) chiede una nuova password. Prima di generarla, '
                                    'verifica con il negozio indicato (ad esempio con una telefonata) che la richiesta sia '
                                    'partita davvero da loro. Poi apri "Richieste reset password", premi Genera password e '
                                    'comunica la password temporanea al negozio.',
                                    link=_link_avviso_reset(richiesta), utente=bp, importante=True)
                return Response({'detail': MSG_RESET_BP, 'bp': True})
        return Response({'detail': 'Richiesta registrata. Se l\'account è abilitato, l\'Admin ti invierà una password temporanea.'})


def _esegui_reset_password(target, actor):
    password = genera_password_temporanea()
    with transaction.atomic():
        target.imposta_password_temporanea(password)
        target.save()
        revoca_sessioni(target)
        gestite = list(RichiestaResetPassword.objects.filter(user=target, stato='pending'))
        RichiestaResetPassword.objects.filter(pk__in=[r.pk for r in gestite]).update(
            stato='completata', processed_by=actor, processed_at=timezone.now())
        _chiudi_avvisi_reset(gestite)
    log_audit(actor, 'modifica', 'utente', target, 'Reset password con password temporanea individuale')
    return password


def _chiudi_avvisi_reset(richieste):
    """Richiesta gestita (da chiunque): l'avviso ai BP non serve più."""
    from avvisi.models import Avviso
    Avviso.objects.filter(link__in=[_link_avviso_reset(r) for r in richieste]).update(attivo=False)


class IsAdminOrBP(IsAdmin):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso in ('admin', 'pcbp')


class RichiesteResetPasswordView(APIView):
    """GET — richieste in attesa: tutte per l'Admin, quelle dei negozi gestiti per il P&C BP."""
    permission_classes = [IsAdminOrBP]

    def get(self, request):
        return Response(RichiestaResetPasswordSerializer(richieste_reset_visibili(request.user), many=True).data)


class RichiestaResetPasswordDetailView(APIView):
    """POST {azione: 'reset'|'rifiuta'}. Con 'reset' la password viene mostrata solo in questa risposta."""
    permission_classes = [IsAdminOrBP]

    def post(self, request, pk):
        richiesta = get_object_or_404(richieste_reset_visibili(request.user), pk=pk)
        azione = request.data.get('azione')
        if azione == 'reset':
            return Response({'password_temporanea': _esegui_reset_password(richiesta.user, request.user)})
        if azione == 'rifiuta':
            richiesta.stato = 'rifiutata'
            richiesta.processed_by = request.user
            richiesta.processed_at = timezone.now()
            richiesta.save()
            _chiudi_avvisi_reset([richiesta])
            return Response({'ok': True})
        return Response({'detail': 'Azione non valida.'}, status=400)


class UserResetPasswordView(APIView):
    """POST /users/<id>/reset-password/ — reset diretto da Gestione Account (solo Admin)."""
    permission_classes = [IsAdmin]

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        return Response({'password_temporanea': _esegui_reset_password(target, request.user)})


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        data = dict(UserDetailSerializer(request.user).data)
        # People&Culture: elenco aggiornato dei negozi tra cui scegliere (id e nome).
        data['negozi_elenco'] = dati_utente_login(request.user)['negozi_gestiti']
        return Response(data)

    # Nessuna modifica del proprio profilo da qui: workplace, livello, email e stato li
    # gestiscono Admin/HO/Store da Gestione Account, la password /auth/cambia-password/.


# Un profilo Store o P&C creato da Account non ha il suo negozio in Gestione Store e poi
# non si può più né modificare né disattivare: nascono solo da Gestione Store.
LIVELLI_DA_GESTIONE_STORE = ('store', 'pc')
MSG_CREA_DA_GESTIONE_STORE = ('I profili Store e People&Culture si creano da Gestione Store, '
                              'insieme al negozio: qui non si possono assegnare.')


class UserListCreateView(generics.ListCreateAPIView):
    permission_classes = [CanManageUsers]
    pagination_class = None

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return UserDetailSerializer
        return UserListSerializer

    def get_queryset(self):
        user = self.request.user
        qs = User.objects.select_related('store', 'ruolo').filter(is_active=True)
        # I Retail Assistant "leggeri" non compaiono negli elenchi: solo su richiesta (?ra=1 per
        # includerli, es. iscrizioni agli assessment; ?ra=solo per la loro pagina).
        ra = self.request.query_params.get('ra')
        qs = qs.filter(profilo_ra=True) if ra == 'solo' else qs if ra == '1' else qs.filter(profilo_ra=False)
        if opera_per_negozio(user):
            qs = qs.filter(store_id=negozio_attivo_id(user))
        store_id = self.request.query_params.get('store')
        if store_id:
            qs = qs.filter(store_id=store_id)
        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied, ValidationError
        livello_chi_crea = self.request.user.livello_accesso
        if livello_chi_crea not in ('admin', 'ho'):
            raise PermissionDenied('Solo Admin e HO possono creare utenti.')
        livello_nuovo = serializer.validated_data.get('livello_accesso', 'base')
        if livello_chi_crea == 'ho' and livello_nuovo != 'base':
            raise ValidationError({'livello_accesso': "HO può creare solo profili Base: gli altri li crea l'Admin."})
        if livello_nuovo in LIVELLI_DA_GESTIONE_STORE:
            raise ValidationError({'livello_accesso': MSG_CREA_DA_GESTIONE_STORE})
        if not serializer.validated_data.get('store'):
            raise ValidationError({'store': 'Il workplace è obbligatorio.'})
        ruolo = serializer.validated_data.get('ruolo')
        if ruolo and ruolo.nome == 'GWU RA-TM':
            raise ValidationError({'ruolo': 'I profili GWU RA-TM si creano dalla sezione Percorsi GWU RA-TM.'})
        instance = serializer.save()
        log_audit(self.request.user, 'crea', 'utente', instance,
                  f'Nuovo utente creato: {instance.email}')


class UserDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [CanManageUsers]
    serializer_class = UserDetailSerializer

    def get_queryset(self):
        user = self.request.user
        if user.livello_accesso in ('admin', 'ho'):
            return User.objects.select_related('store', 'ruolo').all()
        if opera_per_negozio(user):
            return User.objects.filter(store_id=negozio_attivo_id(user))
        return User.objects.none()

    def _verifica_profilo_protetto(self, target):
        from rest_framework.exceptions import PermissionDenied
        if self.request.user.livello_accesso == 'ho' and target.livello_accesso not in LIVELLI_GESTITI_DA_HO:
            raise PermissionDenied("HO può modificare o disattivare solo i profili Base: gli altri li gestisce l'Admin.")

    # Il profilo Store e il profilo People&Culture del negozio sono legati a Gestione Store,
    # che li riscrive a ogni modifica del negozio: questi dati si cambiano solo da lì.
    CAMPI_DA_GESTIONE_STORE = ('email', 'cognome', 'nome', 'store', 'livello_accesso', 'is_active')
    MSG_DA_GESTIONE_STORE = ('I profili Store e People&Culture del negozio si modificano da Gestione Store '
                             '(email, nome, negozio e disattivazione).')

    @staticmethod
    def _gestito_da_store(target):
        return target.livello_accesso == 'pc' or e_profilo_del_negozio(target)

    def perform_update(self, serializer):
        from rest_framework.exceptions import ValidationError
        self._verifica_profilo_protetto(serializer.instance)
        if self._gestito_da_store(serializer.instance):
            cambiati = [c for c in self.CAMPI_DA_GESTIONE_STORE
                        if c in serializer.validated_data and serializer.validated_data[c] != getattr(serializer.instance, c)]
            if 'negozi_gestiti' in serializer.validated_data and serializer.instance.livello_accesso == 'pc':
                cambiati.append('negozi_gestiti')  # il People&Culture ha solo il proprio negozio
            if cambiati:
                raise ValidationError({'detail': self.MSG_DA_GESTIONE_STORE})
        livello_chi_modifica = self.request.user.livello_accesso
        nuovo_livello = serializer.validated_data.get('livello_accesso')
        if nuovo_livello and livello_chi_modifica == 'ho' and nuovo_livello not in LIVELLI_GESTITI_DA_HO:
            raise ValidationError({'livello_accesso': 'HO può assegnare solo il livello Base.'})
        if nuovo_livello and opera_per_negozio(self.request.user) and nuovo_livello != serializer.instance.livello_accesso:
            raise ValidationError({'livello_accesso': 'Lo Store non può cambiare il livello di accesso.'})
        if (nuovo_livello in LIVELLI_DA_GESTIONE_STORE
                and nuovo_livello != serializer.instance.livello_accesso):
            raise ValidationError({'livello_accesso': MSG_CREA_DA_GESTIONE_STORE})
        if 'store' in serializer.validated_data and not serializer.validated_data.get('store'):
            raise ValidationError({'store': 'Il workplace è obbligatorio.'})

        FIELD_LABELS = {
            'cognome': 'Cognome', 'nome': 'Nome', 'email': 'Email',
            'sesso': 'Sesso', 'livello_accesso': 'Livello accesso',
            'store': 'Store', 'codice_matricola': 'Matricola', 'ruolo': 'Ruolo',
            'foto': 'Foto profilo', 'commento_mapping': 'Commento mapping',
            'long_absence': 'Long absence', 'is_active': 'Stato account',
        }
        RUOLO_LEVEL = {
            'Retail Assistant': 1,
            'Team Manager': 2, 'Team Manager Visual': 2,
            'Department Manager': 3, 'Visual Manager': 3,
            'Assistant Manager': 4,
            'Store Manager': 5,
        }

        instance = serializer.instance
        old = {}
        for field in serializer.validated_data:
            if field == 'password':
                continue
            if field in ('store', 'ruolo'):
                old[field] = getattr(instance, f'{field}_id', None)
            else:
                old[field] = getattr(instance, field, None)
        old_ruolo_nome = instance.ruolo.nome if instance.ruolo else ''
        old_store_nome = instance.store.nome if instance.store else ''

        instance = serializer.save()

        changed = []
        for field, new_val in serializer.validated_data.items():
            if field == 'password':
                changed.append('Password')
                continue
            if field in ('store', 'ruolo'):
                new_id = new_val.id if new_val else None
                if old.get(field) != new_id:
                    changed.append(FIELD_LABELS.get(field, field))
            else:
                if old.get(field) != new_val:
                    changed.append(FIELD_LABELS.get(field, field))

        detail = f"Modificato: {', '.join(changed)}" if changed else 'Nessuna modifica'
        log_audit(self.request.user, 'modifica', 'utente', instance, detail)

        today = timezone.now().date()

        # Auto-create percorso when ruolo changes
        new_ruolo = serializer.validated_data.get('ruolo')
        if 'ruolo' in serializer.validated_data and (new_ruolo.id if new_ruolo else None) != old.get('ruolo'):
            new_ruolo_nome = new_ruolo.nome if new_ruolo else ''
            old_level = RUOLO_LEVEL.get(old_ruolo_nome, 0)
            new_level = RUOLO_LEVEL.get(new_ruolo_nome, 0)
            if new_level > old_level:
                tipo = 'promozione'
            else:
                tipo = 'cambio_ruolo'
            desc = f'Da {old_ruolo_nome} a {new_ruolo_nome}' if old_ruolo_nome else new_ruolo_nome
            PercorsoCrescita.objects.create(
                user=instance,
                data=today,
                tipo_evento=tipo,
                ruolo_nome=new_ruolo_nome,
                store_nome=instance.store.nome if instance.store else '',
                descrizione=desc,
                created_by=self.request.user,
            )

        # Auto-create percorso when store changes
        new_store = serializer.validated_data.get('store')
        if 'store' in serializer.validated_data and (new_store.id if new_store else None) != old.get('store'):
            new_store_nome = new_store.nome if new_store else ''
            desc = f'Trasferimento da {old_store_nome} a {new_store_nome}' if old_store_nome else new_store_nome
            PercorsoCrescita.objects.create(
                user=instance,
                data=today,
                tipo_evento='trasferimento',
                ruolo_nome=instance.ruolo.nome if instance.ruolo else '',
                store_nome=new_store_nome,
                descrizione=desc,
                created_by=self.request.user,
            )

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        self._verifica_profilo_protetto(instance)
        if self._gestito_da_store(instance):
            return Response({'detail': self.MSG_DA_GESTIONE_STORE}, status=status.HTTP_400_BAD_REQUEST)
        instance.is_active = False
        instance.save()
        log_audit(request.user, 'disattiva', 'utente', instance,
                  f'Utente disattivato: {instance.email}')
        return Response(status=status.HTTP_204_NO_CONTENT)


class DisattivatIListView(generics.ListAPIView):
    # Admin e Admin EHS vedono tutti; store, P&C e P&C BP solo il negozio su cui lavorano (sola lettura).
    permission_classes = [IsAuthenticated]
    serializer_class = UserListSerializer
    # Tutti, non solo i primi 50: la pagina Account disattivati non sfoglia le pagine.
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        qs = User.objects.filter(is_active=False, profilo_ra=self.request.query_params.get('ra') == 'solo').select_related('store', 'ruolo')
        if user.livello_accesso in ('admin', 'admin_ehs'):
            return qs
        if opera_per_negozio(user) and negozio_attivo_id(user):
            return qs.filter(store_id=negozio_attivo_id(user))
        return qs.none()


class CercaDisattivatiView(APIView):
    """GET /users/cerca-disattivati/?q=… (17/12/2026): nella ricerca di Gestione account compaiono
    anche i disattivati che corrispondono al testo, senza entrare nell'elenco degli attivi."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response([])
        qs = User.objects.filter(is_active=False, profilo_ra=False).select_related('store', 'ruolo')
        if user.livello_accesso in ('admin', 'admin_ehs', 'ho'):
            pass
        elif opera_per_negozio(user) and negozio_attivo_id(user):
            qs = qs.filter(store_id=negozio_attivo_id(user))
        else:
            return Response([])
        for parola in q.split():
            qs = qs.filter(Q(cognome__icontains=parola) | Q(nome__icontains=parola) | Q(email__icontains=parola))
        return Response([
            {'id': u.id, 'cognome': u.cognome, 'nome': u.nome,
             'store_nome': u.store.nome if u.store_id else '', 'ruolo_nome': u.ruolo.nome if u.ruolo_id else ''}
            for u in qs.order_by('cognome', 'nome')[:10]
        ])


class RoleListCreateView(generics.ListCreateAPIView):
    serializer_class = RoleSerializer
    queryset = Role.objects.all()

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAdminOrHO()]


class RoleDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAdminOrHO]
    serializer_class = RoleSerializer
    queryset = Role.objects.all()


class PercorsoCrescitaListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsAdminOrHOOrAreaEHS]
    serializer_class = PercorsoCrescitaSerializer

    def get_queryset(self):
        user_id = self.kwargs.get('user_id')
        return PercorsoCrescita.objects.filter(user_id=user_id).select_related('created_by')


class PercorsoCrescitaDeleteView(APIView):
    permission_classes = [IsAdmin]  # solo l'Admin elimina un percorso di crescita

    def delete(self, request, pk):
        from datetime import timedelta
        from stores.models import Store
        try:
            entry = PercorsoCrescita.objects.select_related('user', 'user__ruolo', 'user__store').get(pk=pk)
        except PercorsoCrescita.DoesNotExist:
            return Response(status=404)
        if timezone.now() - entry.created_at > timedelta(days=15):
            return Response({'detail': 'Eliminazione consentita solo entro 15 giorni dalla creazione.'}, status=403)
        latest = PercorsoCrescita.objects.filter(user=entry.user).order_by('-data', '-created_at').first()
        if not latest or latest.pk != entry.pk:
            return Response({'detail': 'Puoi eliminare solo l\'ultima variazione.'}, status=403)

        target_user = entry.user
        revert_fields = []

        if entry.tipo_evento in ('promozione', 'cambio_ruolo'):
            # Previous entry of the same type gives us the old role name
            prev = PercorsoCrescita.objects.filter(
                user=target_user, tipo_evento__in=('promozione', 'cambio_ruolo')
            ).exclude(pk=pk).order_by('-data', '-created_at').first()

            old_role_name = prev.ruolo_nome if prev else None

            # Fallback: parse description "Da X a Y" (role names are safe to split)
            if not old_role_name and entry.descrizione.startswith('Da ') and ' a ' in entry.descrizione:
                old_role_name = entry.descrizione[3:].split(' a ', 1)[0]

            if old_role_name:
                try:
                    old_role = Role.objects.get(nome=old_role_name)
                    target_user.ruolo = old_role
                    revert_fields.append('ruolo')
                except Role.DoesNotExist:
                    pass

        elif entry.tipo_evento == 'trasferimento':
            # Previous transfer entry gives us the old store name
            prev = PercorsoCrescita.objects.filter(
                user=target_user, tipo_evento='trasferimento'
            ).exclude(pk=pk).order_by('-data', '-created_at').first()

            old_store_name = prev.store_nome if prev else None

            if old_store_name:
                try:
                    old_store = Store.objects.get(nome=old_store_name)
                    target_user.store = old_store
                    revert_fields.append('store')
                except Store.DoesNotExist:
                    pass

        if revert_fields:
            target_user.save(update_fields=revert_fields)

        detail = f'Eliminato percorso: {TIPO_LABEL_AUDIT.get(entry.tipo_evento, entry.tipo_evento)}'
        if entry.descrizione:
            detail += f' — {entry.descrizione}'
        entry.delete()
        log_audit(request.user, 'elimina', 'utente', target_user, detail)
        return Response(status=204)


# Il profilo in sola lettura (guest) vede in Development solo questo percorso di esempio.
COGNOME_DEVELOPMENT_GUEST = 'Alaimo'


# Development (13/12/2026): le persone del Regional Office 979 le vede solo l'Admin.
CODICE_NEGOZIO_NASCOSTO_DEVELOPMENT = '979'


def nascosto_in_development(chi_guarda, persona):
    return (chi_guarda.livello_accesso != 'admin' and persona.store_id is not None
            and persona.store.codice_store == CODICE_NEGOZIO_NASCOSTO_DEVELOPMENT)


class DevelopmentSearchView(APIView):
    permission_classes = [IsAdminOrHOOrAreaEHS]

    def get(self, request):
        qs = User.objects.filter(is_active=True, profilo_ra=False).select_related('store', 'ruolo')
        nome = request.query_params.get('nome', '').strip()
        ruolo_id = request.query_params.get('ruolo', '').strip()
        store_id = request.query_params.get('store', '').strip()

        if request.user.sola_lettura:
            # Dati anonimizzati: i filtri non servono, si mostra solo il percorso di esempio.
            qs = qs.filter(cognome__iexact=COGNOME_DEVELOPMENT_GUEST)
            return Response(UserListSerializer(qs[:50], many=True).data)
        if not (nome or ruolo_id or store_id):
            return Response([])
        if request.user.livello_accesso != 'admin':
            qs = qs.exclude(store__codice_store=CODICE_NEGOZIO_NASCOSTO_DEVELOPMENT)

        if nome:
            qs = qs.filter(Q(cognome__icontains=nome) | Q(nome__icontains=nome))
        if ruolo_id:
            qs = qs.filter(ruolo_id=ruolo_id)
        if store_id:
            qs = qs.filter(store_id=store_id)

        serializer = UserListSerializer(qs[:50], many=True)
        return Response(serializer.data)


class UserDevelopmentDetailView(APIView):
    permission_classes = [IsAdminOrHOOrAreaEHS]

    def get(self, request, pk):
        try:
            user = User.objects.select_related('store', 'ruolo').get(pk=pk)
        except User.DoesNotExist:
            return Response({'detail': 'Non trovato.'}, status=404)
        if request.user.sola_lettura and user.cognome.lower() != COGNOME_DEVELOPMENT_GUEST.lower():
            return Response({'detail': 'Non trovato.'}, status=404)
        if nascosto_in_development(request.user, user):
            return Response({'detail': 'Non trovato.'}, status=404)
        percorso = PercorsoCrescita.objects.filter(user=user).select_related('created_by').order_by('-data')

        # Activity participations
        iscrizioni = (
            Iscrizione.objects
            .filter(user=user)
            .select_related('evento', 'evento__attivita', 'evento__host')
            .order_by('-evento__data', '-evento__ora_inizio')
        )
        attivita_list = [
            {
                'id': i.id,
                'evento_id': i.evento_id,
                'data': i.evento.data.isoformat(),
                'ora_inizio': str(i.evento.ora_inizio)[:5],
                'ore_totali': float(i.evento.ore_totali) if i.evento.ore_totali else None,
                'attivita_nome': i.evento.attivita.nome,
                'attivita_tipologia': i.evento.attivita.tipologia,
                'modalita': i.evento.modalita_partecipazione,
                'host': i.evento.host.descrizione if i.evento.host else '',
                'stato': i.stato,
            }
            for i in iscrizioni
        ]

        return Response({
            'user': UserDetailSerializer(user).data,
            'percorso': PercorsoCrescitaSerializer(percorso, many=True).data,
            'attivita': attivita_list,
        })


class AuditLogListView(generics.ListAPIView):
    permission_classes = [IsAdmin]
    serializer_class = AuditLogSerializer
    pagination_class = None

    def get_queryset(self):
        p = self.request.query_params
        qs = AuditLog.objects.select_related('actor').order_by('-created_at')
        if p.get('tipo'):
            qs = qs.filter(target_tipo=p['tipo'])
        if p.get('azione'):
            qs = qs.filter(azione=p['azione'])
        if p.get('search'):
            qs = qs.filter(
                Q(actor__cognome__icontains=p['search']) |
                Q(actor__nome__icontains=p['search']) |
                Q(target_repr__icontains=p['search']) |
                Q(dettaglio__icontains=p['search'])
            )
        if p.get('data_da'):
            qs = qs.filter(created_at__date__gte=p['data_da'])
        if p.get('data_a'):
            qs = qs.filter(created_at__date__lte=p['data_a'])
        return qs[:2000]


def _compute_stats(query_params):
    from events.models import Evento
    from participants.models import Iscrizione
    from django.db.models import Sum, Count, FloatField
    from django.db.models.functions import Coalesce
    from collections import defaultdict

    attivita_id = query_params.get('attivita')
    tipologia = query_params.get('tipologia')
    data_da = query_params.get('data_da')
    data_a = query_params.get('data_a')

    # Le attività EHS hanno le loro Stats (sezione EHS) e non si sommano a queste (02/12/2026).
    from events.models import TipologiaAttivita
    eventi_qs = Evento.objects.select_related('attivita').exclude(attivita__tipologia=TipologiaAttivita.EHS)
    if attivita_id:
        eventi_qs = eventi_qs.filter(attivita_id=attivita_id)
    if tipologia:
        eventi_qs = eventi_qs.filter(attivita__tipologia=tipologia)
    if data_da:
        eventi_qs = eventi_qs.filter(data__gte=data_da)
    if data_a:
        eventi_qs = eventi_qs.filter(data__lte=data_a)

    from django.db.models import Q
    from events.edizioni import PARTECIPATO, chiave, esiti_partecipazione

    # Un'edizione su più giornate conta una volta sola (edizioni, modalità, partecipanti);
    # un evento di una giornata è un'edizione a sé.
    per_attivita = {}
    for e in eventi_qs:
        voce = per_attivita.setdefault(e.attivita_id, {'nome': e.attivita.nome, 'edizioni': set(),
                                                       'modalita': defaultdict(set)})
        k = chiave(e.id, e.edizione_id)
        voce['edizioni'].add(k)
        voce['modalita'][e.modalita_partecipazione].add(k)
    chiavi_valide = set().union(*(v['edizioni'] for v in per_attivita.values()))
    edizioni_ids = {k[1] for k in chiavi_valide if k[0] == 'ed'}

    # Partecipante = presente a tutte le giornate dell'edizione (i "parziali" non contano).
    esiti = esiti_partecipazione(Iscrizione.objects.filter(
        Q(evento__in=eventi_qs) | Q(evento__edizione_id__in=edizioni_ids)))
    sessi = dict(User.objects.filter(id__in={u for u, _ in esiti}).values_list('id', 'sesso'))
    # Chi non ha il sesso indicato (N.S. o vuoto) viene conteggiato tra le donne.
    maschi_map, femmine_map = defaultdict(int), defaultdict(int)
    for (user_id, k), (esito_persona, att_id) in esiti.items():
        if esito_persona != PARTECIPATO or k not in chiavi_valide:
            continue
        if sessi.get(user_id) == 'M':
            maschi_map[att_id] += 1
        else:
            femmine_map[att_id] += 1

    # Ore-persona: ore di ogni giornata x presenti a quella giornata (anche se parziali).
    event_data = {e.id: (float(e.ore_totali or 0), e.attivita_id) for e in eventi_qs}
    ore_maschi_map = defaultdict(float)
    ore_femmine_map = defaultdict(float)
    for g in (Iscrizione.objects.filter(
        evento__in=eventi_qs, stato='partecipato'
    ).values('evento_id', 'user__sesso').annotate(n=Count('id'))):
        ore_ev, att_id = event_data.get(g['evento_id'], (0, None))
        if att_id is None:
            continue
        if g['user__sesso'] == 'M':
            ore_maschi_map[att_id] += ore_ev * g['n']
        else:
            ore_femmine_map[att_id] += ore_ev * g['n']

    result = []
    for att_id, voce in per_attivita.items():
        result.append({
            'attivita_id': att_id,
            'attivita_nome': voce['nome'],
            'num_edizioni': len(voce['edizioni']),
            # Ore erogate = ore della formazione x persone presenti (ore-persona).
            'ore_erogate': round(ore_maschi_map.get(att_id, 0) + ore_femmine_map.get(att_id, 0), 2),
            'maschi': maschi_map.get(att_id, 0),
            'ore_maschi': round(ore_maschi_map.get(att_id, 0), 2),
            'femmine': femmine_map.get(att_id, 0),
            'ore_femmine': round(ore_femmine_map.get(att_id, 0), 2),
            'ns': 0,
            'presenza': len(voce['modalita']['presenza']),
            'online': len(voce['modalita']['online']),
            'blended': len(voce['modalita']['blended']),
        })

    result.sort(key=lambda x: x['attivita_nome'])

    totale = {
        'num_edizioni': sum(r['num_edizioni'] for r in result),
        'ore_erogate': round(sum(r['ore_erogate'] for r in result), 2),
        'maschi': sum(r['maschi'] for r in result),
        'ore_maschi': round(sum(r['ore_maschi'] for r in result), 2),
        'femmine': sum(r['femmine'] for r in result),
        'ore_femmine': round(sum(r['ore_femmine'] for r in result), 2),
        'ns': sum(r['ns'] for r in result),
        'presenza': sum(r['presenza'] for r in result),
        'online': sum(r['online'] for r in result),
        'blended': sum(r['blended'] for r in result),
    }
    return result, totale


class StatsView(APIView):
    """GET /stats/ — consuntivi attività per admin/HO/area."""
    permission_classes = [IsAdminOrHOOrArea]  # Admin EHS ha le Stats EHS (02/12/2026)

    def get(self, request):
        # Calcolo sempre al momento: con la cache le presenze appena segnate o
        # i dati appena importati comparivano solo dopo un'ora.
        result, totale = _compute_stats(request.query_params)
        return Response({'totale': totale, 'per_attivita': result})


class StatsExportView(APIView):
    """GET /stats/export/ — scarica Excel con i consuntivi."""
    permission_classes = [IsAdminOrHOOrArea]

    def get(self, request):
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        from django.http import HttpResponse

        result, totale = _compute_stats(request.query_params)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Stats Formazione'

        headers = [
            'Attività', 'Edizioni', 'Ore Erogate',
            'Maschi', 'Ore M', 'Femmine', 'Ore F',
            'N.S.', 'In Presenza', 'Online', 'Blended',
        ]
        ws.append(headers)
        header_fill = PatternFill('solid', fgColor='1D4ED8')
        header_font = Font(color='FFFFFF', bold=True)
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='center')

        for r in result:
            ws.append([
                r['attivita_nome'], r['num_edizioni'], r['ore_erogate'],
                r['maschi'], r['ore_maschi'], r['femmine'], r['ore_femmine'],
                r['ns'] or 0, r['presenza'], r['online'], r['blended'],
            ])

        # Totals row
        tot_row = [
            'TOTALE', totale['num_edizioni'], totale['ore_erogate'],
            totale['maschi'], totale['ore_maschi'], totale['femmine'], totale['ore_femmine'],
            totale['ns'], totale['presenza'], totale['online'], totale['blended'],
        ]
        ws.append(tot_row)
        last_row = ws.max_row
        tot_fill = PatternFill('solid', fgColor='E5E7EB')
        tot_font = Font(bold=True)
        for cell in ws[last_row]:
            cell.fill = tot_fill
            cell.font = tot_font

        ws.column_dimensions['A'].width = 40
        for col in ['B', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'J', 'K']:
            ws.column_dimensions[col].width = 14

        response = HttpResponse(
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = 'attachment; filename="stats_formazione.xlsx"'
        wb.save(response)
        from .audit import filtri_leggibili, log_download
        log_download(request.user, 'Export Excel Stats', f'{len(result)} attività',
                     filtri_leggibili(request.query_params, ('data_da', 'data_a', 'tipologia', 'attivita', 'anno')))
        return response


def prossima_matricola_libera():
    """Il numero più alto + 1, a 5 cifre, contando sia i profili sia le richieste di
    creazione ancora in attesa: due richieste aperte insieme non prendono lo stesso numero."""
    numeri = list(User.objects.exclude(codice_matricola='').values_list('codice_matricola', flat=True))
    numeri += list(RichiestaCreazioneProfilo.objects.filter(stato='pending')
                   .exclude(codice_matricola='').values_list('codice_matricola', flat=True))
    massimo = max((int(m) for m in numeri if str(m).isdigit()), default=0)
    return str(massimo + 1).zfill(5)


class NextMatricolaView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        codice = prossima_matricola_libera()
        return Response({
            'codice_matricola': codice,
            'email': f'{codice}@kollegas.it',
        })


class RichiestaCreazionoProfiloListCreateView(generics.ListCreateAPIView):
    serializer_class = RichiestaCreazionoProfiloSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        if user.livello_accesso in ('admin', 'ho'):
            return RichiestaCreazioneProfilo.objects.select_related(
                'richiedente', 'richiedente__store', 'store', 'ruolo', 'processed_by'
            ).filter(visto_ho=False)
        if opera_per_negozio(user):
            return RichiestaCreazioneProfilo.objects.select_related(
                'richiedente', 'richiedente__store', 'store', 'ruolo', 'processed_by'
            ).filter(richiedente=user, visto_store=False)
        return RichiestaCreazioneProfilo.objects.none()

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied, ValidationError
        if not opera_per_negozio(self.request.user):
            raise PermissionDenied('Solo gli utenti Store possono inviare richieste di creazione profilo.')
        if serializer.validated_data.get('livello_accesso', 'base') != 'base':
            raise ValidationError({'livello_accesso': 'Gli store possono richiedere solo profili Base.'})
        if not serializer.validated_data.get('store'):
            raise ValidationError({'store': 'Il workplace è obbligatorio.'})
        serializer.save(richiedente=self.request.user)


class RichiestaCreazionoProfiloDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get_object(self, pk):
        try:
            return RichiestaCreazioneProfilo.objects.select_related(
                'richiedente', 'store', 'ruolo'
            ).get(pk=pk)
        except RichiestaCreazioneProfilo.DoesNotExist:
            return None

    def patch(self, request, pk):
        richiesta = self.get_object(pk)
        if not richiesta:
            return Response({'detail': 'Non trovata.'}, status=404)

        livello = request.user.livello_accesso

        # Azione "visto": store segna la propria, admin/HO segna la propria
        if request.data.get('visto'):
            if livello in ('admin', 'ho'):
                richiesta.visto_ho = True
                richiesta.save(update_fields=['visto_ho'])
            elif opera_per_negozio(request.user) and richiesta.richiedente == request.user:
                richiesta.visto_store = True
                richiesta.save(update_fields=['visto_store'])
            else:
                return Response({'detail': 'Non autorizzato.'}, status=403)
            return Response({'ok': True})

        # Azione approvazione/rifiuto: solo admin/HO (HO solo per i profili Base)
        if livello not in ('admin', 'ho'):
            return Response({'detail': 'Non autorizzato.'}, status=403)
        if livello == 'ho' and richiesta.livello_accesso not in LIVELLI_GESTITI_DA_HO:
            return Response({'detail': "HO gestisce solo le richieste di profili Base: questa la gestisce l'Admin."}, status=403)

        if richiesta.stato != 'pending':
            return Response({'detail': 'Richiesta già processata.'}, status=400)

        nuovo_stato = request.data.get('stato')
        if nuovo_stato not in ('approvata', 'rifiutata'):
            return Response({'detail': 'Stato non valido. Usare "approvata" o "rifiutata".'}, status=400)

        if nuovo_stato == 'approvata':
            # Email automatica (<matricola>@kollegas.it) già presa da un profilo creato nel frattempo:
            # si assegna in automatico il primo numero libero, invece di bloccare l'approvazione.
            automatica = richiesta.email.lower() == f'{richiesta.codice_matricola}@kollegas.it'.lower()
            occupata = (User.objects.filter(email__iexact=richiesta.email).exists()
                        or (richiesta.codice_matricola and
                            User.objects.filter(codice_matricola=richiesta.codice_matricola).exists()))
            if automatica and occupata:
                richiesta.codice_matricola = prossima_matricola_libera()
                richiesta.email = f'{richiesta.codice_matricola}@kollegas.it'
            if User.objects.filter(email__iexact=richiesta.email).exists():
                return Response({'detail': f'Email {richiesta.email} già registrata.'}, status=400)
            new_user = User(
                cognome=richiesta.cognome,
                nome=richiesta.nome,
                email=richiesta.email,
                sesso=richiesta.sesso,
                livello_accesso=richiesta.livello_accesso,
                store=richiesta.store,
                codice_matricola=richiesta.codice_matricola,
                ruolo=richiesta.ruolo,
                commento_mapping=richiesta.commento_mapping,
            )
            new_user.imposta_password_temporanea(password_comune())
            new_user.save()
            log_audit(request.user, 'crea', 'utente', new_user,
                      f'Utente creato da richiesta store #{richiesta.id}: {new_user.email}')

        richiesta.stato = nuovo_stato
        richiesta.processed_by = request.user
        richiesta.processed_at = timezone.now()
        richiesta.save()
        return Response(RichiestaCreazionoProfiloSerializer(richiesta).data)


class RichiestaEliminazioneProfiloListCreateView(generics.ListCreateAPIView):
    serializer_class = RichiestaEliminazioneProfiloSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        if user.livello_accesso in ('admin', 'ho'):
            return RichiestaEliminazioneProfilo.objects.select_related(
                'target_user', 'richiedente', 'richiedente__store', 'processed_by'
            ).filter(visto_ho=False)
        if opera_per_negozio(user):
            return RichiestaEliminazioneProfilo.objects.select_related(
                'target_user', 'richiedente', 'richiedente__store', 'processed_by'
            ).filter(richiedente=user, visto_store=False)
        return RichiestaEliminazioneProfilo.objects.none()

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        if not opera_per_negozio(self.request.user):
            raise PermissionDenied('Solo gli utenti Store possono inviare richieste di eliminazione profilo.')
        target = serializer.validated_data['target_user']
        if target.store_id != negozio_attivo_id(self.request.user):
            raise PermissionDenied('Puoi chiedere di eliminare solo i profili del tuo negozio.')
        serializer.save(
            richiedente=self.request.user,
            snap_nome=f'{target.cognome} {target.nome}',
        )


class RichiestaEliminazioneProfiloDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get_object(self, pk):
        try:
            return RichiestaEliminazioneProfilo.objects.select_related('target_user').get(pk=pk)
        except RichiestaEliminazioneProfilo.DoesNotExist:
            return None

    def patch(self, request, pk):
        richiesta = self.get_object(pk)
        if not richiesta:
            return Response({'detail': 'Non trovata.'}, status=404)
        livello = request.user.livello_accesso

        if request.data.get('visto'):
            if livello in ('admin', 'ho'):
                richiesta.visto_ho = True
                richiesta.save(update_fields=['visto_ho'])
            elif opera_per_negozio(request.user) and richiesta.richiedente == request.user:
                richiesta.visto_store = True
                richiesta.save(update_fields=['visto_store'])
            else:
                return Response({'detail': 'Non autorizzato.'}, status=403)
            return Response({'ok': True})

        if livello not in ('admin', 'ho'):
            return Response({'detail': 'Non autorizzato.'}, status=403)
        if livello == 'ho' and richiesta.target_user.livello_accesso not in LIVELLI_GESTITI_DA_HO:
            return Response({'detail': "HO gestisce solo le richieste su profili Base: questa la gestisce l'Admin."}, status=403)
        if richiesta.stato != 'pending':
            return Response({'detail': 'Richiesta già processata.'}, status=400)

        nuovo_stato = request.data.get('stato')
        if nuovo_stato not in ('approvata', 'rifiutata'):
            return Response({'detail': 'Stato non valido.'}, status=400)

        if nuovo_stato == 'approvata':
            target = richiesta.target_user
            target.is_active = False
            target.save(update_fields=['is_active'])
            log_audit(request.user, 'disattiva', 'utente', target,
                      f'Disattivato su richiesta store #{richiesta.id}')

        richiesta.stato = nuovo_stato
        richiesta.processed_by = request.user
        richiesta.processed_at = timezone.now()
        richiesta.save()
        return Response(RichiestaEliminazioneProfiloSerializer(richiesta).data)


class AccountBadgeView(APIView):
    """GET /account-badge/ — conta richieste pending per il puntino rosso in sidebar."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        livello = request.user.livello_accesso
        if livello not in ('admin', 'ho'):
            return Response({'count': 0})
        creazioni = RichiestaCreazioneProfilo.objects.filter(stato='pending')
        eliminazioni = RichiestaEliminazioneProfilo.objects.filter(stato='pending')
        if livello == 'ho':  # l'HO decide solo sui profili Base
            creazioni = creazioni.filter(livello_accesso__in=LIVELLI_GESTITI_DA_HO)
            eliminazioni = eliminazioni.filter(target_user__livello_accesso__in=LIVELLI_GESTITI_DA_HO)
        count = creazioni.count() + eliminazioni.count()
        return Response({'count': count})


class UserDocListCreateView(APIView):
    """GET/POST /users/<user_id>/docs/"""
    permission_classes = [IsAuthenticated]

    def _can_access(self, request, target_user_id):
        u = request.user
        if u.livello_accesso in ('admin', 'ho'):
            return True
        if opera_per_negozio(u):
            try:
                target = User.objects.get(pk=target_user_id)
                return target.store_id is not None and target.store_id == negozio_attivo_id(u)
            except User.DoesNotExist:
                pass
        return False

    def get(self, request, user_id):
        if not self._can_access(request, user_id):
            return Response({'detail': 'Non autorizzato.'}, status=403)
        docs = UserDocument.objects.filter(user_id=user_id).select_related('uploaded_by')
        in_attesa = set(RichiestaEliminazioneDocumento.objects.filter(documento__in=docs, stato='pending')
                        .values_list('documento_id', flat=True))
        return Response([
            {'id': d.id, 'nome_file': d.nome_file, 'created_at': d.created_at,
             'caricato_da': d.uploaded_by.email if d.uploaded_by_id else '',
             'eliminazione_richiesta': d.id in in_attesa}
            for d in docs
        ])

    def post(self, request, user_id):
        u = request.user
        if u.livello_accesso not in ('admin', 'ho') and not opera_per_negozio(u):
            return Response({'detail': 'Non autorizzato.'}, status=403)
        if not self._can_access(request, user_id):
            return Response({'detail': 'Non autorizzato.'}, status=403)
        uploaded = request.FILES.get('file')
        if not uploaded:
            return Response({'detail': 'File mancante.'}, status=400)
        nome = request.data.get('nome_file') or uploaded.name
        doc = UserDocument.objects.create(
            user_id=user_id,
            nome_file=nome,
            file=uploaded,
            uploaded_by=u,
        )
        return Response({'id': doc.id, 'nome_file': doc.nome_file, 'created_at': doc.created_at,
                         'caricato_da': u.email}, status=201)


ORE_ELIMINAZIONE_DOC_NEGOZIO = 24


class UserDocDetailView(APIView):
    """DELETE /docs/<pk>/  |  GET /docs/<pk>/ (serve file)"""
    permission_classes = [IsAuthenticated]

    def _get_doc(self, pk):
        try:
            return UserDocument.objects.select_related('user').get(pk=pk)
        except UserDocument.DoesNotExist:
            return None

    def _can_access(self, request, doc):
        u = request.user
        if u.livello_accesso in ('admin', 'ho'):
            return True
        if opera_per_negozio(u):
            return doc.user.store_id is not None and doc.user.store_id == negozio_attivo_id(u)
        return False

    def get(self, request, pk):
        from django.http import FileResponse
        doc = self._get_doc(pk)
        if not doc:
            return Response({'detail': 'Non trovato.'}, status=404)
        if not self._can_access(request, doc):
            return Response({'detail': 'Non autorizzato.'}, status=403)
        try:
            contenuto = doc.file.open('rb')
        except FileNotFoundError:
            return Response({'detail': 'File non più disponibile sul server: va ricaricato.'}, status=410)
        response = FileResponse(contenuto, content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="{doc.nome_file}"'
        from .audit import log_download
        log_download(request.user, 'Documento persona', f'{doc.user.nome_completo} — {doc.nome_file}', target_id=doc.id)
        return response

    def delete(self, request, pk):
        u = request.user
        doc = self._get_doc(pk)
        if not doc:
            return Response({'detail': 'Non trovato.'}, status=404)
        # 17/12/2026: l'Admin elimina sempre; l'HO solo i documenti caricati da sé; il negozio
        # solo entro 24 ore dal caricamento, poi deve chiedere all'Admin.
        if u.livello_accesso == 'ho' and doc.uploaded_by_id != u.id:
            return Response({'detail': 'Puoi eliminare solo i documenti caricati da te.'}, status=403)
        if opera_per_negozio(u) and timezone.now() - doc.created_at > timedelta(hours=ORE_ELIMINAZIONE_DOC_NEGOZIO):
            return Response({'detail': "Sono passate più di 24 ore dal caricamento: per eliminarlo chiedi all'Admin."},
                            status=403)
        if not self._can_access(request, doc):
            return Response({'detail': 'Non autorizzato.'}, status=403)
        doc.file.delete(save=False)
        doc.delete()
        return Response(status=204)
