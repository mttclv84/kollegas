from rest_framework import serializers
from datetime import timedelta

from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, Throttled
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from .negozio import e_profilo_del_negozio, etichetta_profilo, gestisce_piu_negozi
from .accesso import MESSAGGIO_TENTATIVI, ha_accesso, messaggio_senza_accesso, password_comune, revoca_sessioni
from .models import (
    User, Role, PercorsoCrescita, AuditLog, RichiestaCreazioneProfilo, RichiestaEliminazioneProfilo,
    RichiestaResetPassword,
)

TENTATIVI_MASSIMI = 10
MINUTI_BLOCCO = 15


def dati_utente_login(user):
    return {
        'id': user.id,
        'email': user.email,
        'nome_completo': user.nome_completo,
        'cognome': user.cognome,
        'nome': user.nome,
        'livello_accesso': user.livello_accesso,
        'ruolo_nome': user.ruolo.nome if user.ruolo_id else '',
        'store_id': user.store_id,
        'store_nome': str(user.store) if user.store else None,
        'foto': user.foto.url if user.foto else None,
        'sola_lettura': user.sola_lettura,
        'deve_cambiare_password': user.deve_cambiare_password,
        'password_scadenza': user.password_scadenza,
        # People&Culture: i negozi tra cui scegliere quello su cui lavorare.
        'negozi_gestiti': ([{'id': s.id, 'nome': s.nome} for s in user.negozi_gestiti.order_by('nome')]
                           if gestisce_piu_negozi(user) else []),
    }


def _registra_tentativo_fallito(user):
    User.objects.filter(pk=user.pk).update(tentativi_falliti=F('tentativi_falliti') + 1)
    user.refresh_from_db(fields=['tentativi_falliti'])
    numero = user.tentativi_falliti
    if numero >= TENTATIVI_MASSIMI:
        User.objects.filter(pk=user.pk).update(
            tentativi_falliti=0, bloccato_fino=timezone.now() + timedelta(minutes=MINUTI_BLOCCO))
        _log_accesso_fallito(user, user.email, f'Password errata ({numero}° tentativo): accesso bloccato per {MINUTI_BLOCCO} minuti')
    else:
        _log_accesso_fallito(user, user.email, f'Password errata ({numero}° tentativo di {TENTATIVI_MASSIMI})')


def _log_accesso_fallito(account, email, dettaglio):
    """Audit Log (solo Admin): tentativo di accesso non riuscito. La password digitata non si salva mai."""
    try:
        AuditLog.objects.create(actor=account, azione='accesso_fallito', target_tipo='Accesso',
                                target_id=account.id if account else None,
                                target_repr=(account.nome_completo if account else (email or '')[:150]),
                                dettaglio=dettaglio)
    except Exception:
        pass


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token['email'] = user.email
        token['nome_completo'] = user.nome_completo
        token['livello_accesso'] = user.livello_accesso
        token['store_id'] = user.store_id
        return token

    def validate(self, attrs):
        account = User.objects.filter(email=attrs.get('email')).first()
        if account and account.bloccato_fino and account.bloccato_fino > timezone.now():
            _log_accesso_fallito(account, account.email, 'Tentativo durante il blocco per troppi errori')
            raise Throttled(detail=MESSAGGIO_TENTATIVI)
        try:
            data = super().validate(attrs)
        except AuthenticationFailed:
            utente = getattr(self, 'user', None)
            # Credenziali corrette ma accesso non consentito: messaggio esplicito (403).
            if utente is not None and utente.is_active and not ha_accesso(utente):
                _log_accesso_fallito(utente, utente.email, 'Profilo senza accesso a Kollegas')
                raise PermissionDenied(messaggio_senza_accesso(utente))
            if utente is None and account:
                if account.is_active:
                    _registra_tentativo_fallito(account)
                else:
                    _log_accesso_fallito(account, account.email, 'Account disattivato')
            elif utente is None:
                _log_accesso_fallito(None, attrs.get('email'), 'Email non registrata in Kollegas')
            raise
        if self.user.tentativi_falliti or self.user.bloccato_fino:
            User.objects.filter(pk=self.user.pk).update(tentativi_falliti=0, bloccato_fino=None)
        data['user'] = dati_utente_login(self.user)
        User.objects.filter(pk=self.user.pk).update(last_login=timezone.now())
        AuditLog.objects.create(actor=self.user, azione='accesso', target_tipo='Accesso',
                                target_id=self.user.id, target_repr=self.user.nome_completo)
        return data


class RoleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Role
        fields = ['id', 'nome']


class UserListSerializer(serializers.ModelSerializer):
    store_nome = serializers.CharField(source='store.nome', read_only=True)
    ruolo_nome = serializers.CharField(source='ruolo.nome', read_only=True)
    # Data dell'ultimo accesso: la vede solo l'Admin.
    last_login = serializers.SerializerMethodField()
    # Negozi del People&Culture (letti solo per i P&C: pochi, niente query per gli altri).
    negozi_gestiti = serializers.SerializerMethodField()
    # Profilo Store del negozio: email, nome, negozio e stato si cambiano da Gestione Store.
    profilo_negozio = serializers.SerializerMethodField()

    def get_profilo_negozio(self, obj):
        return e_profilo_del_negozio(obj)

    def get_negozi_gestiti(self, obj):
        return [s.id for s in obj.negozi_gestiti.all()] if gestisce_piu_negozi(obj) else []

    def get_last_login(self, obj):
        request = self.context.get('request')
        if request and getattr(request.user, 'livello_accesso', None) == 'admin' and obj.last_login:
            return obj.last_login
        return None

    class Meta:
        model = User
        fields = [
            'id', 'cognome', 'nome', 'email', 'sesso', 'livello_accesso',
            'store', 'store_nome', 'codice_matricola', 'ruolo', 'ruolo_nome',
            'foto', 'commento_mapping', 'long_absence', 'is_active', 'created_at', 'last_login',
            'negozi_gestiti', 'profilo_negozio',
        ]


class UserDetailSerializer(serializers.ModelSerializer):
    store_nome = serializers.CharField(source='store.nome', read_only=True)
    ruolo_nome = serializers.CharField(source='ruolo.nome', read_only=True)
    password = serializers.CharField(write_only=True, required=False)

    class Meta:
        model = User
        fields = [
            'id', 'cognome', 'nome', 'email', 'sesso', 'livello_accesso',
            'store', 'store_nome', 'codice_matricola', 'ruolo', 'ruolo_nome',
            'foto', 'commento_mapping', 'long_absence', 'is_active',
            'created_at', 'updated_at', 'password', 'deve_cambiare_password', 'password_scadenza',
            'negozi_gestiti',
        ]
        read_only_fields = ['created_at', 'updated_at', 'deve_cambiare_password', 'password_scadenza']
        extra_kwargs = {'negozi_gestiti': {'required': False}}

    def validate_livello_accesso(self, value):
        # Il People&Culture è il profilo di un negozio: lo crea e lo modifica Gestione Store.
        if value == 'pc' and (self.instance is None or self.instance.livello_accesso != 'pc'):
            raise serializers.ValidationError('Il profilo People&Culture del negozio si crea da Gestione Store.')
        return value

    def _solo_admin_negozi(self, validated_data):
        """I negozi del People&Culture li assegna solo l'Admin."""
        if 'negozi_gestiti' not in validated_data:
            return None
        request = self.context.get('request')
        if not request or request.user.livello_accesso != 'admin':
            raise PermissionDenied("Solo l'Admin assegna i negozi del People&Culture.")
        return validated_data.pop('negozi_gestiti')

    def create(self, validated_data):
        negozi = self._solo_admin_negozi(validated_data)
        password = validated_data.pop('password', None) or password_comune()
        user = User(**validated_data)
        user.imposta_password_temporanea(password)
        user.save()
        if negozi is not None:
            user.negozi_gestiti.set(negozi)
        return user

    def update(self, instance, validated_data):
        negozi = self._solo_admin_negozi(validated_data)
        password = validated_data.pop('password', None)
        if password:
            request = self.context.get('request')
            if not request or request.user.livello_accesso != 'admin':
                raise PermissionDenied('Solo l\'Admin può reimpostare una password.')
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if password:
            instance.imposta_password_temporanea(password)
        instance.save()
        if negozi is not None:
            instance.negozi_gestiti.set(negozi)
        if password:
            revoca_sessioni(instance)
        return instance


class RichiestaResetPasswordSerializer(serializers.ModelSerializer):
    utente_nome = serializers.CharField(source='user.nome_completo', read_only=True)
    email = serializers.CharField(source='user.email', read_only=True)
    livello_accesso = serializers.CharField(source='user.livello_accesso', read_only=True)
    store_nome = serializers.CharField(source='user.store.nome', read_only=True, default='')

    class Meta:
        model = RichiestaResetPassword
        fields = ['id', 'user', 'utente_nome', 'email', 'livello_accesso', 'store_nome', 'stato', 'created_at']


class PercorsoCrescitaSerializer(serializers.ModelSerializer):
    created_by_nome = serializers.CharField(source='created_by.nome_completo', read_only=True)

    class Meta:
        model = PercorsoCrescita
        fields = ['id', 'user', 'data', 'tipo_evento', 'ruolo_nome', 'store_nome', 'descrizione', 'created_by', 'created_by_nome', 'created_at']
        read_only_fields = ['created_at', 'created_by']

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        return super().create(validated_data)


class RichiestaCreazionoProfiloSerializer(serializers.ModelSerializer):
    richiedente_nome = serializers.CharField(source='richiedente.nome_completo', read_only=True)
    richiedente_store = serializers.SerializerMethodField()
    richiedente_profilo = serializers.SerializerMethodField()
    store_nome = serializers.CharField(source='store.nome', read_only=True)
    ruolo_nome = serializers.CharField(source='ruolo.nome', read_only=True)

    class Meta:
        model = RichiestaCreazioneProfilo
        fields = [
            'id', 'richiedente', 'richiedente_nome', 'richiedente_store', 'richiedente_profilo',
            'cognome', 'nome', 'email', 'sesso', 'livello_accesso',
            'store', 'store_nome', 'codice_matricola', 'ruolo', 'ruolo_nome',
            'commento_mapping', 'stato', 'visto_ho', 'visto_store',
            'processed_by', 'processed_at', 'created_at',
        ]
        read_only_fields = ['richiedente', 'stato', 'processed_by', 'processed_at', 'created_at']

    # Per il People&Culture conta il negozio per cui ha chiesto, non quello in cui lavora.
    def get_richiedente_store(self, obj):
        negozio = obj.store if gestisce_piu_negozi(obj.richiedente) else obj.richiedente.store
        return negozio.nome if negozio else None

    def get_richiedente_profilo(self, obj):
        return etichetta_profilo(obj.richiedente)

    def validate(self, attrs):
        # Nelle nuove richieste il ruolo è obbligatorio: chi approva deve sempre vederlo.
        if self.instance is None and not attrs.get('ruolo'):
            raise serializers.ValidationError({'ruolo': 'Indica il ruolo del nuovo profilo.'})
        ruolo = attrs.get('ruolo')
        if self.instance is None and ruolo is not None and getattr(ruolo, 'nome', None) == 'GWU RA-TM':
            raise serializers.ValidationError({'ruolo': 'I profili GWU RA-TM si creano dalla sezione Percorsi GWU RA-TM.'})
        return attrs


class RichiestaEliminazioneProfiloSerializer(serializers.ModelSerializer):
    richiedente_nome = serializers.CharField(source='richiedente.nome_completo', read_only=True)
    richiedente_store = serializers.SerializerMethodField()
    richiedente_profilo = serializers.SerializerMethodField()
    target_livello = serializers.CharField(source='target_user.livello_accesso', read_only=True, default='')
    target_ruolo = serializers.CharField(source='target_user.ruolo.nome', read_only=True, default='')

    class Meta:
        model = RichiestaEliminazioneProfilo
        fields = [
            'id', 'target_user', 'target_livello', 'target_ruolo', 'richiedente', 'richiedente_nome', 'richiedente_store',
            'richiedente_profilo', 'snap_nome', 'stato', 'visto_ho', 'visto_store',
            'processed_by', 'processed_at', 'created_at',
        ]
        read_only_fields = ['richiedente', 'snap_nome', 'stato', 'processed_by', 'processed_at', 'created_at']

    def get_richiedente_store(self, obj):
        negozio = obj.target_user.store if gestisce_piu_negozi(obj.richiedente) else obj.richiedente.store
        return negozio.nome if negozio else None

    def get_richiedente_profilo(self, obj):
        return etichetta_profilo(obj.richiedente)


class AuditLogSerializer(serializers.ModelSerializer):
    actor_nome = serializers.CharField(source='actor.nome_completo', read_only=True)
    actor_livello = serializers.CharField(source='actor.get_livello_accesso_display', read_only=True)

    class Meta:
        model = AuditLog
        fields = ['id', 'actor', 'actor_nome', 'actor_livello', 'azione', 'target_tipo', 'target_id', 'target_repr', 'dettaglio', 'created_at']


