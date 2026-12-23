from django.conf import settings
from django.db import models

from . import regole


class PercorsoGWU(models.Model):
    """Una persona in un'edizione del percorso GWU RA-TM (dal file di monitoring di P&C).

    Le persone dello storico che non sono in Kollegas restano qui senza profilo (utente vuoto):
    nome e cognome si salvano comunque, così lo storico resta completo."""

    PROVENIENZA_CHOICES = [('INT', 'Interno'), ('EST', 'Esterno')]
    RUOLO_CHOICES = [('TM', 'TM'), ('VM', 'VM')]
    SESSO_CHOICES = [('M', 'M'), ('F', 'F')]
    ESITO_CHOICES = [
        ('positivo', 'Positivo'),
        ('negativo', 'Negativo'),
        ('dimesso', 'Dimesso'),
        ('interruzione', 'Interruzione percorso'),
        ('pdp', 'Mancato superamento pdp'),
        ('na', 'Non applicabile'),
    ]
    ESITI_NEGATIVI = ('negativo', 'dimesso', 'interruzione', 'pdp')
    PREFERENZA_CHOICES = [('nord', 'Area Nord'), ('centro_sud', 'Area Centro-Sud'), ('nazionale', 'Nazionale')]
    CONFERMA_TI_CHOICES = [('da_confermare', 'Da confermare'), ('si', 'Sì'), ('no', 'No'), ('na', 'Non applicabile')]
    CONFERMA_TRASFERIMENTO_CHOICES = [('si', 'Sì'), ('no', 'No'), ('alto', 'Alto'), ('medio', 'Medio'), ('basso', 'Basso')]

    utente = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name='percorsi_gwu')
    cognome = models.CharField(max_length=100)
    nome = models.CharField(max_length=100)
    sesso = models.CharField(max_length=1, choices=SESSO_CHOICES, blank=True)
    fy = models.CharField('FY', max_length=10, blank=True)
    edizione = models.CharField(max_length=10, blank=True)
    ruolo_target = models.CharField(max_length=2, choices=RUOLO_CHOICES, default='TM')
    provenienza = models.CharField(max_length=3, choices=PROVENIENZA_CHOICES)
    citta_origine = models.CharField(max_length=100, blank=True)
    citta_residenza = models.CharField(max_length=100, blank=True)
    store_partenza = models.ForeignKey('stores.Store', null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='percorsi_gwu_partenza')
    data_start = models.DateField()
    esito_ra = models.CharField('Esito fase RA', max_length=15, choices=ESITO_CHOICES, blank=True)
    esito_tm_training = models.CharField('Esito TM in training', max_length=15, choices=ESITO_CHOICES, blank=True)
    preferenza_territoriale = models.CharField(max_length=12, choices=PREFERENZA_CHOICES, blank=True)
    preferenza_flessibile = models.BooleanField(default=False)
    preferenza_note = models.CharField(max_length=200, blank=True)
    store_destinazione = models.ForeignKey('stores.Store', null=True, blank=True, on_delete=models.SET_NULL,
                                           related_name='percorsi_gwu_destinazione')
    destinazione_inserita_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                                 on_delete=models.SET_NULL, related_name='+')
    destinazione_inserita_il = models.DateTimeField(null=True, blank=True)
    nso = models.BooleanField('NSO', null=True, blank=True)
    # Calcolata dalle regole alla creazione; per lo storico vale la data del file.
    data_nomina = models.DateField()
    conferma_trasferimento = models.CharField(max_length=6, choices=CONFERMA_TRASFERIMENTO_CHOICES, blank=True)
    conferma_ti = models.CharField('Conferma TI', max_length=15, choices=CONFERMA_TI_CHOICES, blank=True)
    rinuncia_ti = models.BooleanField('Rinuncia conferma TI', null=True, blank=True)
    attivo_dopo_nomina = models.BooleanField(null=True, blank=True)
    data_uscita = models.DateField('Data leavers', null=True, blank=True)
    note = models.TextField(blank=True)

    # Richiesta dell'esito ai negozi (Excel o, in futuro, ai P&C BP).
    feedback_richiesto_il = models.DateField(null=True, blank=True)
    # Valutazioni dei P&C BP del negozio di partenza (pulsante VALUTA).
    FLUSSO_CHOICES = [('alto', 'Alto flusso'), ('medio', 'Medio flusso'), ('basso', 'Basso flusso')]
    commento_ra = models.TextField(blank=True)
    commento_tm = models.TextField(blank=True)
    store_consigliato = models.CharField(max_length=6, choices=FLUSSO_CHOICES, blank=True)
    valutazione_ra_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    valutazione_ra_il = models.DateTimeField(null=True, blank=True)
    valutazione_tm_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    valutazione_tm_il = models.DateTimeField(null=True, blank=True)
    # Esito negativo: il ritorno a Retail Assistant scatta dal 1° del mese successivo all'esito.
    downgrade_dal = models.DateField(null=True, blank=True)
    # Automatismi già eseguiti (ognuno una volta sola).
    ruolo_inizio_applicato = models.BooleanField(default=False)
    esito_applicato = models.BooleanField(default=False)
    trasferimento_applicato = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Percorso GWU RA-TM'
        verbose_name_plural = 'Percorsi GWU RA-TM'
        ordering = ['-data_start', 'cognome', 'nome']

    def __str__(self):
        return f'{self.cognome} {self.nome} ({self.edizione})'

    def save(self, *args, **kwargs):
        from django.utils import timezone
        self.aggiorna_downgrade(timezone.localdate())
        if kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'downgrade_dal'})
        super().save(*args, **kwargs)

    # --- Calendario ---
    @property
    def fine_percorso_calcolata(self):
        return regole.fine_percorso(self.data_start, self.provenienza)

    @property
    def data_richiesta_feedback(self):
        return regole.data_richiesta_feedback(self.data_nomina)

    @property
    def scadenza_trasferimento(self):
        return regole.scadenza_trasferimento(self.data_nomina)

    # --- Esiti ---
    @property
    def esito_negativo(self):
        return self.esito_ra in self.ESITI_NEGATIVI or self.esito_tm_training in self.ESITI_NEGATIVI

    @property
    def esito_finale(self):
        """'positivo', uno degli esiti negativi, o '' se non ancora deciso."""
        if self.esito_ra in self.ESITI_NEGATIVI:
            return self.esito_ra
        if self.esito_tm_training in self.ESITI_NEGATIVI:
            return self.esito_tm_training
        if self.esito_tm_training == 'positivo' and (self.provenienza == 'INT' or self.esito_ra == 'positivo'):
            return 'positivo'
        return ''

    def fase(self, oggi):
        """'ra', 'tm_training', 'nominato', 'uscito', 'futuro' o 'da_decidere' (percorso finito senza esito)."""
        if self.esito_negativo:
            return 'uscito'
        if oggi < self.data_start:
            return 'futuro'
        if oggi >= self.data_nomina:
            return 'nominato' if self.esito_finale == 'positivo' else 'da_decidere'
        if oggi < regole.inizio_tm_training(self.data_start, self.provenienza):
            return 'ra'
        return 'tm_training'

    def aggiorna_downgrade(self, oggi):
        """Da chiamare quando cambiano gli esiti: con un esito negativo il ritorno a Retail Assistant
        è fissato al 1° del mese successivo; se l'esito torna non negativo, non c'è più."""
        if self.esito_negativo:
            if not self.downgrade_dal:
                self.downgrade_dal = regole.aggiungi_mesi(regole.primo_del_mese(oggi), 1)
        else:
            self.downgrade_dal = None

    @property
    def fine_fase_ra(self):
        """Solo EST: ultimo giorno del 3° mese."""
        return regole.inizio_tm_training(self.data_start, 'EST') - regole.datetime.timedelta(days=1)

    def aperto(self, oggi):
        """Il percorso guida ancora l'account: dall'inizio fino al trasferimento nel negozio di destinazione,
        e comunque mai oltre i 12 mesi (poi il profilo prosegue come tutti gli altri)."""
        if self.esito_negativo or self.in_storico(oggi):
            return False
        return not (self.fase(oggi) == 'nominato' and self.trasferimento_applicato)

    def in_storico(self, oggi):
        """Regola della sezione (10/12/2026): dopo 12 mesi dall'inizio il nome passa nello Storico GWU,
        qualunque sia l'esito. L'account Kollegas invece resta com'è (si disattiva solo a mano)."""
        return oggi >= regole.data_ingresso_storico(self.data_start)

    def seniority_mesi(self, oggi):
        """Mesi da TM di ruolo (fino all'uscita, se c'è)."""
        if self.esito_finale != 'positivo' or oggi < self.data_nomina:
            return None
        return regole.mesi_tra(self.data_nomina, min(self.data_uscita or oggi, oggi))


class ConfigurazioneGWU(models.Model):
    """Impostazioni della sezione (una sola riga)."""
    link_sharepoint = models.URLField('Cartella SharePoint motivi uscita', max_length=500, blank=True)
    ultimo_controllo_giornaliero = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = 'Configurazione GWU'

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class BloccoDestinazioni(models.Model):
    """"Salva e blocca" delle destinazioni di un blocco (stessa edizione, stessa provenienza, stessa
    nomina). Se non c'è, il blocco è aperto. Per cambiare una destinazione bloccata l'Area Manager
    chiede lo sblocco e l'Admin lo autorizza (la riga allora si cancella)."""
    STATO_CHOICES = [('bloccato', 'Bloccato'), ('richiesta', 'Sblocco richiesto')]

    edizione = models.CharField(max_length=10)
    provenienza = models.CharField(max_length=3)
    data_nomina = models.DateField()
    stato = models.CharField(max_length=10, choices=STATO_CHOICES, default='bloccato')
    bloccato_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    bloccato_il = models.DateTimeField(auto_now_add=True)
    richiesta_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='+')
    richiesta_il = models.DateTimeField(null=True, blank=True)
    motivo = models.CharField(max_length=300, blank=True)

    class Meta:
        verbose_name = 'Blocco destinazioni GWU'
        constraints = [models.UniqueConstraint(fields=['edizione', 'provenienza', 'data_nomina'],
                                               name='un_blocco_per_gruppo_gwu')]

    @property
    def chiave(self):
        return chiave_gruppo(self.edizione, self.provenienza, self.data_nomina)


class ComunicazioneDestinazioni(models.Model):
    """Interruttore dell'Admin su un blocco delle destinazioni: se c'è la riga, in cima al blocco
    compare "COMUNICAZIONE INVIATA AGLI STORE" per tutti. Si accende e si spegne a piacere,
    anche su un blocco bloccato."""
    edizione = models.CharField(max_length=10)
    provenienza = models.CharField(max_length=3)
    data_nomina = models.DateField()
    inviata_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    inviata_il = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Comunicazione destinazioni GWU'
        constraints = [models.UniqueConstraint(fields=['edizione', 'provenienza', 'data_nomina'],
                                               name='una_comunicazione_per_gruppo_gwu')]

    @property
    def chiave(self):
        return chiave_gruppo(self.edizione, self.provenienza, self.data_nomina)


def chiave_gruppo(edizione, provenienza, data_nomina):
    """Le destinazioni si gestiscono per scadenza (decisione del 18/12/2026): tutte le persone con la
    stessa data di nomina stanno nello stesso gruppo, qualunque sia l'edizione (es. 10.26 INT e 7.26 EST).
    Blocchi e comunicazioni nuovi si salvano con edizione e provenienza vuote."""
    return data_nomina.isoformat()


class PinAreaRiservata(models.Model):
    """PIN personale per entrare nell'Area Riservata (salvato cifrato, come le password)."""
    utente = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='pin_area')
    pin_hash = models.CharField(max_length=200)
    tentativi = models.PositiveSmallIntegerField(default=0)
    bloccato_fino = models.DateTimeField(null=True, blank=True)
    creato_il = models.DateTimeField(auto_now_add=True)


class SessionePin(models.Model):
    """Una verifica del PIN riuscita: vale 8 ore, scade prima dopo 30 minuti senza uso."""
    utente = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='sessioni_pin')
    chiave = models.CharField(max_length=64, unique=True)
    creata_il = models.DateTimeField(auto_now_add=True)
    ultimo_uso = models.DateTimeField()


class RichiestaResetPin(models.Model):
    STATI = [('pending', 'In attesa'), ('azzerato', 'PIN azzerato'), ('rifiutata', 'Rifiutata')]
    utente = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='richieste_reset_pin')
    stato = models.CharField(max_length=10, choices=STATI, default='pending')
    creata_il = models.DateTimeField(auto_now_add=True)
    gestita_da = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    gestita_il = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-creata_il']


class AvvisoAutomaticoGWU(models.Model):
    """Avvisi automatici già mandati (22/12/2026), per non ripeterli: apertura della valutazione
    finale (data = nomina) o della fase RA (data = apertura). Vedi gwu/avvisi.py."""
    TIPI = [('finale', 'Valutazione finale e destinazioni'), ('ra', 'Valutazione fase RA')]
    tipo = models.CharField(max_length=10, choices=TIPI)
    data_riferimento = models.DateField()
    inviato_il = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Avviso automatico GWU'
        constraints = [models.UniqueConstraint(fields=['tipo', 'data_riferimento'], name='avviso_gwu_una_volta')]
