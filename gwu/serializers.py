from django.utils import timezone
from rest_framework import serializers

from . import regole
from .models import PercorsoGWU


class PercorsoGWUSerializer(serializers.ModelSerializer):
    store_partenza_nome = serializers.CharField(source='store_partenza.nome', read_only=True, default='')
    store_partenza_codice = serializers.CharField(source='store_partenza.codice_store', read_only=True, default='')
    store_destinazione_nome = serializers.CharField(source='store_destinazione.nome', read_only=True, default='')
    store_destinazione_codice = serializers.CharField(source='store_destinazione.codice_store', read_only=True, default='')
    destinazione_inserita_da_nome = serializers.CharField(source='destinazione_inserita_da.nome_completo',
                                                          read_only=True, default='')
    utente_attivo = serializers.BooleanField(source='utente.is_active', read_only=True, default=None)
    utente_ruolo = serializers.CharField(source='utente.ruolo.nome', read_only=True, default='')
    utente_store = serializers.CharField(source='utente.store.nome', read_only=True, default='')
    fase = serializers.SerializerMethodField()
    valutazione_ra_da_nome = serializers.CharField(source='valutazione_ra_da.nome_completo', read_only=True, default='')
    valutazione_tm_da_nome = serializers.CharField(source='valutazione_tm_da.nome_completo', read_only=True, default='')
    aperto = serializers.SerializerMethodField()
    in_storico = serializers.SerializerMethodField()
    esito_finale = serializers.CharField(read_only=True)
    seniority_mesi = serializers.SerializerMethodField()
    mese_percorso = serializers.SerializerMethodField()
    data_richiesta_feedback = serializers.DateField(read_only=True)
    scadenza_trasferimento = serializers.DateField(read_only=True)
    # Solo in creazione: crea anche il profilo Kollegas (email <matricola>@kollegas.it).
    crea_profilo = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = PercorsoGWU
        fields = [
            'id', 'utente', 'cognome', 'nome', 'sesso', 'fy', 'edizione', 'ruolo_target', 'provenienza',
            'citta_origine', 'citta_residenza', 'store_partenza', 'store_partenza_nome', 'store_partenza_codice',
            'data_start', 'esito_ra', 'esito_tm_training', 'preferenza_territoriale', 'preferenza_flessibile',
            'preferenza_note', 'store_destinazione', 'store_destinazione_nome', 'store_destinazione_codice',
            'destinazione_inserita_da_nome', 'destinazione_inserita_il', 'nso', 'data_nomina',
            'conferma_trasferimento', 'conferma_ti', 'rinuncia_ti', 'attivo_dopo_nomina', 'data_uscita', 'note',
            'feedback_richiesto_il', 'commento_ra', 'commento_tm', 'store_consigliato', 'valutazione_ra_da_nome',
            'valutazione_ra_il', 'valutazione_tm_da_nome', 'valutazione_tm_il', 'downgrade_dal', 'ruolo_inizio_applicato', 'esito_applicato', 'trasferimento_applicato',
            'utente_attivo', 'utente_ruolo', 'utente_store', 'fase', 'aperto', 'in_storico', 'esito_finale', 'seniority_mesi',
            'mese_percorso', 'data_richiesta_feedback', 'scadenza_trasferimento', 'crea_profilo',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['destinazione_inserita_il', 'feedback_richiesto_il', 'downgrade_dal',
                            'commento_ra', 'commento_tm', 'store_consigliato', 'valutazione_ra_il', 'valutazione_tm_il', 'ruolo_inizio_applicato',
                            'esito_applicato', 'trasferimento_applicato', 'created_at', 'updated_at']
        extra_kwargs = {'data_nomina': {'required': False}}

    def _oggi(self):
        return timezone.localdate()

    def get_fase(self, obj):
        return obj.fase(self._oggi())

    def get_in_storico(self, obj):
        return obj.in_storico(self._oggi())

    def get_aperto(self, obj):
        return obj.aperto(self._oggi())

    def get_seniority_mesi(self, obj):
        return obj.seniority_mesi(self._oggi())

    def get_mese_percorso(self, obj):
        fase = obj.fase(self._oggi())
        return (regole.mese_della_fase(obj.provenienza, obj.data_start, self._oggi())
                if fase in ('ra', 'tm_training') else None)

    def validate(self, attrs):
        provenienza = attrs.get('provenienza', getattr(self.instance, 'provenienza', None))
        data_start = attrs.get('data_start', getattr(self.instance, 'data_start', None))
        cambia_calendario = self.instance is None or any(
            k in attrs and attrs[k] != getattr(self.instance, k) for k in ('provenienza', 'data_start'))
        # La data di nomina segue le regole, salvo che venga indicata a mano.
        if cambia_calendario and 'data_nomina' not in attrs and provenienza and data_start:
            attrs['data_nomina'] = regole.fine_percorso(data_start, provenienza)
        esito_ra = 'na' if provenienza == 'INT' else attrs.get('esito_ra', getattr(self.instance, 'esito_ra', ''))
        if provenienza == 'EST' and attrs.get('esito_tm_training') and esito_ra != 'positivo':
            raise serializers.ValidationError({'esito_tm_training': 'Il TM in training si valuta solo dopo una fase RA positiva.'})
        if provenienza == 'INT':
            # Gli interni non fanno la fase RA e non hanno la conferma a tempo indeterminato.
            attrs['esito_ra'] = 'na'
            attrs['conferma_ti'] = 'na'
        elif provenienza == 'EST':
            if attrs.get('esito_ra', getattr(self.instance, 'esito_ra', '')) == 'na':
                attrs['esito_ra'] = ''
            if self.instance is None and not attrs.get('conferma_ti'):
                attrs['conferma_ti'] = 'da_confermare'
        if attrs.get('crea_profilo') and not attrs.get('store_partenza'):
            raise serializers.ValidationError({'store_partenza': 'Serve il negozio di partenza per creare il profilo.'})
        return attrs


class DestinazioneSerializer(serializers.ModelSerializer):
    """Per gli Area Manager: solo i dati utili a scegliere il negozio di destinazione."""
    store_partenza_nome = serializers.CharField(source='store_partenza.nome', read_only=True, default='')
    store_partenza_comune = serializers.CharField(source='store_partenza.comune', read_only=True, default='')
    store_destinazione_nome = serializers.CharField(source='store_destinazione.nome', read_only=True, default='')
    destinazione_inserita_da_nome = serializers.CharField(source='destinazione_inserita_da.nome_completo',
                                                          read_only=True, default='')
    scadenza_trasferimento = serializers.DateField(read_only=True)

    class Meta:
        model = PercorsoGWU
        fields = ['id', 'cognome', 'nome', 'edizione', 'ruolo_target', 'provenienza', 'store_partenza_nome',
                  'store_partenza_comune', 'citta_origine', 'citta_residenza', 'preferenza_territoriale', 'preferenza_flessibile', 'preferenza_note',
                  'data_nomina', 'scadenza_trasferimento', 'store_destinazione', 'store_destinazione_nome',
                  'destinazione_inserita_da_nome', 'destinazione_inserita_il', 'trasferimento_applicato', 'nso',
                  'store_consigliato', 'downgrade_dal', 'esito_applicato']
        read_only_fields = [f for f in fields if f not in ('store_destinazione', 'nso')]
