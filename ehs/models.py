from django.db import models


class EHSCorso(models.Model):
    codice = models.CharField(max_length=30, unique=True)  # es. "SCALE"
    nome = models.CharField(max_length=200)
    durata_ore = models.DecimalField(max_digits=5, decimal_places=2)
    descrizione = models.TextField(blank=True)
    attivo = models.BooleanField(default=True)
    # Se valorizzato, alla chiusura aula si calcola la scadenza per ogni
    # partecipante presente. Se null, il corso non prevede scadenza.
    scadenza_giorni = models.PositiveIntegerField(null=True, blank=True)
    # Durata del corso di aggiornamento che rinnova la validità (es. Preposti: 6 ore).
    ore_aggiornamento = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    # Corso di aggiornamento separato (es. "Aggiornamento Preposti"): quando è completato
    # rinnova il corso indicato qui, con la scadenza prevista dall'aggiornamento stesso.
    rinnova = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True, related_name='aggiornamenti',
    )

    class Meta:
        verbose_name = 'Corso EHS'
        verbose_name_plural = 'Corsi EHS'
        ordering = ['nome']

    def __str__(self):
        return self.nome


class EHSOffertaCorso(models.Model):
    """Abbinamento corso ↔ fornitore che lo eroga, con il perimetro di negozi serviti.
    Un corso può essere erogato da più fornitori e un fornitore può erogare più corsi;
    ogni abbinamento vale per tutti i negozi oppure solo per quelli elencati. Un
    fornitore fuori dal perimetro del negozio è richiedibile solo con una richiesta
    eccezionale, che l'EHS Admin approva o rifiuta."""
    corso = models.ForeignKey(EHSCorso, on_delete=models.CASCADE, related_name='offerte')
    fornitore = models.ForeignKey(
        'users.User', on_delete=models.PROTECT, related_name='ehs_offerte',
        limit_choices_to={'livello_accesso': 'fornitore'},
    )
    tutti_negozi = models.BooleanField(default=True)
    negozi = models.ManyToManyField('stores.Store', blank=True, related_name='ehs_offerte')
    # Il primo fornitore registrato sul corso è il principale; quelli aggiunti dopo sono
    # secondari: se lo store ne sceglie uno, la richiesta va validata dall'EHS Admin.
    secondario = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Offerta Corso EHS'
        verbose_name_plural = 'Offerte Corsi EHS'
        unique_together = ('corso', 'fornitore')

    def __str__(self):
        return f'{self.corso} — {self.fornitore}'


class EHSConfigurazione(models.Model):
    """Impostazioni globali della sezione EHS (riga unica, pk=1)."""
    sharepoint_attestati_url = models.URLField(max_length=500, blank=True)
    # Giorno dell'ultima esecuzione degli automatismi giornalieri (avvisi di scadenza):
    # partono al primo accesso del giorno, non essendoci uno schedulatore.
    ultimo_controllo_giornaliero = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = 'Configurazione EHS'
        verbose_name_plural = 'Configurazione EHS'

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class EHSSessione(models.Model):
    # NB: la sessione diventa CONFERMATA nel momento in cui lo store accetta la
    # data proposta dal fornitore (o il fornitore accetta una contro-proposta):
    # a quel punto l'aula è fissata, appare sul calendario EHS e non serve più
    # un passaggio separato di "conferma". La chiusura (marcatura presenze +
    # upload registro compilato) avviene direttamente da CONFERMATA.
    STATO_CHOICES = [
        ('IN_APPROVAZIONE', 'Richiesta eccezionale in approvazione EHS'),
        ('RICHIESTA_INVIATA', 'Richiesta inviata dallo store'),
        ('NON_DISPONIBILE', 'Fornitore non disponibile'),
        ('DATA_PROPOSTA', 'Data proposta dal fornitore'),
        ('DATA_CONTROPROPOSTA', 'Nuova data proposta dallo store'),
        ('CONFERMATA', 'Confermata'),
        ('COMPLETATA', 'Completata'),
        ('ANNULLATA', 'Annullata'),
        ('RIFIUTATA', 'Richiesta eccezionale rifiutata'),
    ]
    MODALITA_CHOICES = [
        ('PRESENZA', 'In presenza'),
        ('ONLINE', 'Online'),
        # E-learning (22/12/2026): nessun minimo, chiusura entro 60 giorni, dati diversi per l'iscrizione.
        ('ELEARNING', 'E-learning'),
    ]

    corso = models.ForeignKey(EHSCorso, on_delete=models.PROTECT, related_name='sessioni')
    negozio = models.ForeignKey('stores.Store', on_delete=models.PROTECT, related_name='ehs_sessioni')
    creata_da = models.ForeignKey(
        'users.User', on_delete=models.PROTECT, related_name='ehs_sessioni_create'
    )
    fornitore = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ehs_sessioni_gestite',
        limit_choices_to={'livello_accesso': 'fornitore'},
    )

    stato = models.CharField(max_length=30, choices=STATO_CHOICES, default='RICHIESTA_INVIATA')

    modalita = models.CharField(max_length=10, choices=MODALITA_CHOICES, default='PRESENZA')
    # Link alla call, inserito dal fornitore per le sessioni online.
    link_online = models.URLField(max_length=500, blank=True)

    # Richiesta eccezionale: lo store chiede un fornitore fuori dal perimetro del
    # proprio negozio. Il fornitore resta in `fornitore_richiesto` (invisibile al
    # fornitore stesso) finché l'EHS Admin non approva; solo allora diventa `fornitore`.
    eccezionale = models.BooleanField(default=False)
    fornitore_richiesto = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ehs_sessioni_richieste_eccezionali',
        limit_choices_to={'livello_accesso': 'fornitore'},
    )
    motivazione_eccezione = models.TextField(blank=True)
    # Richiesta a un fornitore secondario del corso: passa anch'essa da IN_APPROVAZIONE.
    fornitore_secondario = models.BooleanField(default=False)

    data_proposta = models.DateTimeField(null=True, blank=True)
    data_confermata = models.DateTimeField(null=True, blank=True)
    durata_ore = models.DecimalField(max_digits=4, decimal_places=1)

    docente_nome = models.CharField(max_length=200, blank=True, null=True)
    docente_telefono = models.CharField(max_length=30, blank=True, null=True)

    contatto_negozio_nome = models.CharField(max_length=200)
    contatto_negozio_telefono = models.CharField(max_length=30)  # tipicamente cell. P&C

    # Numero di partecipanti previsti, indicativo, inserito dallo store in fase
    # di richiesta (non vincolante sugli iscritti reali).
    partecipanti_previsti = models.PositiveSmallIntegerField(null=True, blank=True)
    # Data facoltativa suggerita dallo store al momento della richiesta, visibile
    # al fornitore come riferimento — non è la data ufficiale (quella è data_proposta).
    data_suggerita_store = models.DateTimeField(null=True, blank=True)
    # Minimo e massimo di partecipanti, indicati dal fornitore con la proposta di data
    # (il minimo non è mai sotto PARTECIPANTI_MINIMI). Sotto il minimo l'aula viene
    # segnalata e poi annullata in automatico (vedi services.controlla_minimo_partecipanti).
    partecipanti_min = models.PositiveSmallIntegerField(null=True, blank=True)
    partecipanti_max = models.PositiveSmallIntegerField(null=True, blank=True)
    avviso_minimo_il = models.DateTimeField(null=True, blank=True)

    registro_file = models.FileField(upload_to='ehs/registri/', null=True, blank=True)

    calendario_evento = models.OneToOneField(
        'events.Evento', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ehs_sessione',
    )

    # Chiusura formale dell'aula (fatta dal fornitore a fine sessione)
    data_chiusura = models.DateTimeField(null=True, blank=True)
    chiusa_da = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ehs_sessioni_chiuse',
        limit_choices_to={'livello_accesso': 'fornitore'},
    )

    # Attestati caricati dal fornitore sulla cartella SharePoint aziendale, anche
    # dopo la chiusura dell'aula: in app resta solo la conferma dell'avvenuto caricamento.
    attestati_caricati_il = models.DateTimeField(null=True, blank=True)
    attestati_caricati_da = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ehs_attestati_caricati',
    )
    # Dopo la chiusura il fornitore carica i documenti in due sezioni (Presenze e
    # Attestati), entro GIORNI_CARICAMENTO_DOCUMENTI: quando ha finito una sezione la
    # segna come completa (la "V" diventa verde). Per gli attestati vale attestati_caricati_il.
    presenze_caricate_il = models.DateTimeField(null=True, blank=True)
    presenze_caricate_da = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ehs_presenze_caricate',
    )

    creata_il = models.DateTimeField(auto_now_add=True)
    aggiornata_il = models.DateTimeField(auto_now=True)
    note = models.TextField(blank=True)

    class Meta:
        verbose_name = 'Sessione EHS'
        verbose_name_plural = 'Sessioni EHS'
        ordering = ['-creata_il']

    def __str__(self):
        return f'{self.corso.codice} — {self.negozio} ({self.stato})'


class EHSSessioneDocumento(models.Model):
    """File caricati dal fornitore dopo la chiusura aula, nella sezione Presenze
    (registro compilato e altri documenti) o Attestati: più file per sessione."""
    TIPO_CHOICES = [
        ('presenze', 'Presenze'),
        ('attestati', 'Attestati'),
    ]
    sessione = models.ForeignKey(EHSSessione, on_delete=models.CASCADE, related_name='documenti')
    tipo = models.CharField(max_length=10, choices=TIPO_CHOICES, default='presenze')
    file = models.FileField(upload_to='ehs/registri_compilati/')
    nome_originale = models.CharField(max_length=255, blank=True)
    caricato_il = models.DateTimeField(auto_now_add=True)
    caricato_da = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ehs_documenti_caricati',
    )
    # Archivio mensile: il documento entra in uno ZIP scaricato da Admin/Admin EHS;
    # allo svuotamento il contenuto viene cancellato da Kollegas (resta solo la riga).
    esportazione = models.ForeignKey(
        'EHSEsportazioneDocumenti', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='documenti',
    )
    archiviato_il = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Documento Sessione EHS'
        verbose_name_plural = 'Documenti Sessioni EHS'
        ordering = ['caricato_il', 'id']

    def __str__(self):
        return self.nome_originale or self.file.name


class EHSEsportazioneDocumenti(models.Model):
    """Scarico mensile dei documenti EHS (ZIP) e successivo svuotamento da Kollegas.
    Un'esportazione alla volta: finché non è svuotata, lo ZIP si può riscaricare."""
    creata_il = models.DateTimeField(auto_now_add=True)
    creata_da = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, related_name='ehs_esportazioni_create',
    )
    numero_file = models.PositiveIntegerField(default=0)
    dimensione = models.PositiveBigIntegerField(default=0)
    scaricata_il = models.DateTimeField(null=True, blank=True)
    scaricata_da = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='ehs_esportazioni_scaricate',
    )
    svuotata_il = models.DateTimeField(null=True, blank=True)
    svuotata_da = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='ehs_esportazioni_svuotate',
    )

    class Meta:
        verbose_name = 'Esportazione documenti EHS'
        verbose_name_plural = 'Esportazioni documenti EHS'
        ordering = ['-creata_il']

    def __str__(self):
        return f'Esportazione {self.creata_il:%Y-%m-%d} ({self.numero_file} file)'


class EHSPartecipante(models.Model):
    sessione = models.ForeignKey(EHSSessione, on_delete=models.CASCADE, related_name='partecipanti')
    utente = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='ehs_partecipazioni')
    iscritto_il = models.DateTimeField(auto_now_add=True)

    # Confermato dal fornitore in fase di chiusura aula
    presente = models.BooleanField(default=False)
    assente_motivo = models.CharField(max_length=200, blank=True, null=True)

    attestato_file = models.FileField(upload_to='ehs/attestati/', null=True, blank=True)
    attestato_caricato_il = models.DateTimeField(null=True, blank=True)

    completato = models.BooleanField(default=False)
    completato_il = models.DateTimeField(null=True, blank=True)

    # Calcolato alla chiusura aula, solo se presente=True e corso.scadenza_giorni valorizzato
    scadenza_formazione = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = 'Partecipante EHS'
        verbose_name_plural = 'Partecipanti EHS'
        unique_together = ('sessione', 'utente')
        ordering = ['sessione', 'utente__cognome']

    def __str__(self):
        return f'{self.utente} — {self.sessione}'


class EHSSessioneLog(models.Model):
    sessione = models.ForeignKey(EHSSessione, on_delete=models.CASCADE, related_name='log')
    stato_precedente = models.CharField(max_length=30, blank=True)
    stato_nuovo = models.CharField(max_length=30)
    utente = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, related_name='ehs_log_azioni')
    timestamp = models.DateTimeField(auto_now_add=True)
    nota = models.TextField(blank=True)

    class Meta:
        verbose_name = 'Log Sessione EHS'
        verbose_name_plural = 'Log Sessioni EHS'
        ordering = ['-timestamp']

    def __str__(self):
        return f'{self.sessione} — {self.stato_precedente}→{self.stato_nuovo}'


class EHSNotificaScadenza(models.Model):
    # Le notifiche nascono dal registro formazioni; `partecipante` resta per quelle
    # generate prima del registro (solo aule Kollegas).
    formazione = models.OneToOneField(
        'EHSFormazione', on_delete=models.CASCADE, null=True, blank=True, related_name='notifica_scadenza'
    )
    partecipante = models.OneToOneField(
        EHSPartecipante, on_delete=models.CASCADE, null=True, blank=True, related_name='notifica_scadenza'
    )
    negozio_destinatario = models.ForeignKey('stores.Store', on_delete=models.CASCADE, related_name='ehs_notifiche_scadenza')
    creata_il = models.DateTimeField(auto_now_add=True)
    letta = models.BooleanField(default=False)
    letta_il = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Notifica Scadenza EHS'
        verbose_name_plural = 'Notifiche Scadenza EHS'
        ordering = ['-creata_il']

    def __str__(self):
        return f'Scadenza {self.formazione or self.partecipante} — {self.negozio_destinatario}'


class EHSNotificaSessioneConfermata(models.Model):
    """Popup sulla home del fornitore quando una sua sessione passa a CONFERMATA."""
    sessione = models.ForeignKey(EHSSessione, on_delete=models.CASCADE, related_name='notifiche_conferma')
    fornitore = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='ehs_notifiche_conferma')
    creata_il = models.DateTimeField(auto_now_add=True)
    letta = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Notifica Conferma Sessione EHS'
        verbose_name_plural = 'Notifiche Conferma Sessione EHS'
        ordering = ['-creata_il']

    def __str__(self):
        return f'Conferma {self.sessione} — {self.fornitore}'


class EHSNotificaDataProposta(models.Model):
    """Popup sulla home dello store quando il fornitore propone (o ripropone) una data."""
    sessione = models.ForeignKey(EHSSessione, on_delete=models.CASCADE, related_name='notifiche_data_proposta')
    negozio_destinatario = models.ForeignKey('stores.Store', on_delete=models.CASCADE, related_name='ehs_notifiche_data_proposta')
    creata_il = models.DateTimeField(auto_now_add=True)
    letta = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Notifica Data Proposta EHS'
        verbose_name_plural = 'Notifiche Data Proposta EHS'
        ordering = ['-creata_il']

    def __str__(self):
        return f'Data proposta {self.sessione} — {self.negozio_destinatario}'


class EHSNotificaSessioneConfermataStore(models.Model):
    """Popup sulla home dello store quando una sua sessione viene confermata
    dall'accettazione del fornitore (contro-proposta accettata)."""
    sessione = models.ForeignKey(EHSSessione, on_delete=models.CASCADE, related_name='notifiche_conferma_store')
    negozio_destinatario = models.ForeignKey('stores.Store', on_delete=models.CASCADE, related_name='ehs_notifiche_conferma_store')
    creata_il = models.DateTimeField(auto_now_add=True)
    letta = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Notifica Conferma Sessione EHS (Store)'
        verbose_name_plural = 'Notifiche Conferma Sessione EHS (Store)'
        ordering = ['-creata_il']

    def __str__(self):
        return f'Conferma {self.sessione} — {self.negozio_destinatario}'


class EHSNotificaNuovaRichiesta(models.Model):
    """Popup + pallino sulla home del fornitore quando gli viene assegnata una
    nuova richiesta (alla creazione o tramite assegnazione successiva)."""
    sessione = models.ForeignKey(EHSSessione, on_delete=models.CASCADE, related_name='notifiche_richiesta')
    fornitore = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='ehs_notifiche_richiesta')
    creata_il = models.DateTimeField(auto_now_add=True)
    letta = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Notifica Nuova Richiesta EHS'
        verbose_name_plural = 'Notifiche Nuova Richiesta EHS'
        ordering = ['-creata_il']

    def __str__(self):
        return f'Nuova richiesta {self.sessione} — {self.fornitore}'


class EHSAvviso(models.Model):
    """Avviso in app legato a una sessione (popup alla prossima apertura): per il
    negozio (`negozio`) oppure per un utente preciso, fornitore o EHS Admin (`utente`)."""
    TIPO_CHOICES = [
        ('minimo_partecipanti', 'Minimo partecipanti non raggiunto'),
        ('annullata_minimo', 'Annullata per minimo partecipanti'),
    ]
    sessione = models.ForeignKey(EHSSessione, on_delete=models.CASCADE, related_name='avvisi')
    tipo = models.CharField(max_length=30, choices=TIPO_CHOICES)
    testo = models.TextField()
    negozio = models.ForeignKey('stores.Store', on_delete=models.CASCADE, null=True, blank=True,
                                related_name='ehs_avvisi')
    utente = models.ForeignKey('users.User', on_delete=models.CASCADE, null=True, blank=True,
                               related_name='ehs_avvisi')
    creata_il = models.DateTimeField(auto_now_add=True)
    letta = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Avviso EHS'
        verbose_name_plural = 'Avvisi EHS'
        ordering = ['creata_il']

    def __str__(self):
        return f'{self.get_tipo_display()} — {self.sessione}'


# --- Formazione obbligatoria (matrice ruoli/mansioni e registro) ---------------

class EHSMansione(models.Model):
    """Mansione EHS di dettaglio assegnata alla persona in aggiunta al ruolo
    (es. Stockroom, Cashoffice, Visual, EHS OPS in Store Lead): fa scattare
    obblighi formativi che il solo ruolo non distingue."""
    nome = models.CharField(max_length=100, unique=True)
    attivo = models.BooleanField(default=True)
    utenti = models.ManyToManyField('users.User', blank=True, related_name='ehs_mansioni')

    class Meta:
        verbose_name = 'Mansione EHS'
        verbose_name_plural = 'Mansioni EHS'
        ordering = ['nome']

    def __str__(self):
        return self.nome


class EHSObbligo(models.Model):
    """Cella della matrice obblighi: il corso è richiesto a chi ha il ruolo oppure
    la mansione indicata (esattamente uno dei due). Con `facoltativo` il corso non è
    obbligatorio ma può essere fatto in anticipo (es. Dirigenti per DM e VM)."""
    corso = models.ForeignKey(EHSCorso, on_delete=models.CASCADE, related_name='obblighi')
    ruolo = models.ForeignKey('users.Role', on_delete=models.CASCADE, null=True, blank=True, related_name='ehs_obblighi')
    mansione = models.ForeignKey(EHSMansione, on_delete=models.CASCADE, null=True, blank=True, related_name='obblighi')
    facoltativo = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Obbligo Formativo EHS'
        verbose_name_plural = 'Obblighi Formativi EHS'
        constraints = [
            models.UniqueConstraint(fields=['corso', 'ruolo'], condition=models.Q(ruolo__isnull=False),
                                    name='ehs_obbligo_corso_ruolo_unico'),
            models.UniqueConstraint(fields=['corso', 'mansione'], condition=models.Q(mansione__isnull=False),
                                    name='ehs_obbligo_corso_mansione_unico'),
            models.CheckConstraint(
                condition=(models.Q(ruolo__isnull=False, mansione__isnull=True)
                           | models.Q(ruolo__isnull=True, mansione__isnull=False)),
                name='ehs_obbligo_ruolo_o_mansione',
            ),
        ]

    def __str__(self):
        chi = self.ruolo or self.mansione
        return f'{chi} → {self.corso}{" (facoltativo)" if self.facoltativo else ""}'


class EHSFormazione(models.Model):
    """Registro delle formazioni EHS svolte da una persona: è la fonte unica per
    stato e scadenze. Si alimenta dalla chiusura aula (fonte 'aula'), dall'import
    dei file storici dei negozi ('import') o da inserimento manuale ('manuale')."""
    FONTE_CHOICES = [
        ('aula', 'Aula EHS'),
        ('import', 'Import storico'),
        ('manuale', 'Inserimento manuale'),
    ]
    utente = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='ehs_formazioni')
    corso = models.ForeignKey(EHSCorso, on_delete=models.PROTECT, related_name='formazioni')
    data = models.DateField()
    ore = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    aggiornamento = models.BooleanField(default=False)
    # Calcolata al salvataggio da data + corso.scadenza_giorni; null = nessuna scadenza.
    scadenza = models.DateField(null=True, blank=True)
    fonte = models.CharField(max_length=10, choices=FONTE_CHOICES)
    partecipante = models.OneToOneField(
        EHSPartecipante, on_delete=models.SET_NULL, null=True, blank=True, related_name='formazione',
    )
    note = models.CharField(max_length=300, blank=True)
    creata_da = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='ehs_formazioni_inserite',
    )
    creata_il = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Formazione EHS svolta'
        verbose_name_plural = 'Formazioni EHS svolte'
        unique_together = ('utente', 'corso', 'data')
        ordering = ['-data']

    def __str__(self):
        return f'{self.utente} — {self.corso} ({self.data})'

    def save(self, *args, **kwargs):
        from datetime import timedelta
        giorni = self.corso.scadenza_giorni
        self.scadenza = self.data + timedelta(days=giorni) if giorni else None
        super().save(*args, **kwargs)


class EHSRichiestaInserimento(models.Model):
    """Richiesta dello store di registrare una formazione svolta ma non arrivata in
    automatico (Panel > Persone e registro). La approva Admin o EHS Admin in
    Richieste di modifica EHS; approvata, la formazione entra nel registro."""
    STATO_CHOICES = [
        ('pending', 'In attesa'),
        ('approvata', 'Approvata'),
        ('rifiutata', 'Rifiutata'),
    ]
    richiedente = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, related_name='ehs_richieste_inserimento',
    )
    utente = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='ehs_inserimenti_richiesti')
    corso = models.ForeignKey(EHSCorso, on_delete=models.CASCADE, related_name='richieste_inserimento')
    data = models.DateField()
    motivazione = models.TextField()
    stato = models.CharField(max_length=10, choices=STATO_CHOICES, default='pending')
    formazione = models.OneToOneField(
        EHSFormazione, on_delete=models.SET_NULL, null=True, blank=True, related_name='richiesta_inserimento',
    )
    processed_by = models.ForeignKey(
        'users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='ehs_inserimenti_decisi',
    )
    processed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Richiesta di inserimento formazione EHS'
        verbose_name_plural = 'Richieste di inserimento formazione EHS'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.utente} — {self.corso} ({self.data}) [{self.stato}]'


class EHSDatiAttestato(models.Model):
    """Dati anagrafici per l'attestato (17/12/2026): codice fiscale, data e luogo di nascita.

    Si chiedono all'iscrizione, li leggono solo il fornitore dell'aula, l'Admin e l'Admin EHS; sono salvati cifrati
    (anche in una copia del database restano illeggibili). Si cancellano: per gli assenti alla
    chiusura dell'aula; per tutti quando il fornitore completa la sezione Attestati, o comunque
    45 giorni dopo la chiusura; insieme all'iscrizione se la persona viene tolta o l'aula annullata."""
    partecipante = models.OneToOneField(EHSPartecipante, on_delete=models.CASCADE, related_name='dati_attestato')
    dati = models.TextField()  # JSON cifrato (Fernet)
    inserito_da = models.ForeignKey('users.User', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    inserito_il = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Dati per attestato (cifrati)'
        verbose_name_plural = 'Dati per attestati (cifrati)'
