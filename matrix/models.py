"""Matrix (Area Riservata, 17/12/2026): Team Ideal, team attuali, vacancies, simulazioni.

Il Team Ideal di ogni negozio è lo StoreCluster già esistente (Gestione Store). Gli spostamenti
decisi qui diventano effettivi sul mapping solo alla data prevista, come i trasferimenti GWU:
fino al giorno prima il negozio resta com'è."""
from django.conf import settings
from django.db import models


class Simulazione(models.Model):
    """Ipotesi di spostamenti salvata da chi la fa: non cambia nulla in Kollegas."""
    nome = models.CharField(max_length=120)
    creata_da = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='simulazioni_matrix')
    creata_il = models.DateTimeField(auto_now_add=True)
    aggiornata_il = models.DateTimeField(auto_now=True)
    # Ritocchi ai numeri fatti direttamente nello schema: {"<negozio_id>": {"TM": +1, "DM": -1}}.
    ritocchi = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-aggiornata_il']

    def __str__(self):
        return self.nome


class MossaSimulazione(models.Model):
    simulazione = models.ForeignKey(Simulazione, on_delete=models.CASCADE, related_name='mosse')
    utente = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    negozio_a = models.ForeignKey('stores.Store', on_delete=models.CASCADE, related_name='+')
    ruolo_a = models.ForeignKey('users.Role', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    data_effettiva = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['id']


class SpostamentoPianificato(models.Model):
    """Spostamento di una persona (decisione del 18/12/2026):
    - 'proposto': inviato all'Admin da una simulazione, non cambia nulla;
    - 'programmato': l'Admin ha premuto COMUNICAZIONE, si applica da solo il giorno `data_effettiva`;
    - 'applicato' / 'annullato'."""
    STATI = [('proposto', 'Proposto'), ('programmato', 'Programmato'), ('applicato', 'Applicato'), ('annullato', 'Annullato')]

    utente = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='spostamenti_matrix')
    negozio_da = models.ForeignKey('stores.Store', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    ruolo_da = models.ForeignKey('users.Role', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    negozio_a = models.ForeignKey('stores.Store', on_delete=models.PROTECT, related_name='+')
    ruolo_a = models.ForeignKey('users.Role', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    data_effettiva = models.DateField(null=True, blank=True)
    nota = models.CharField(max_length=300, blank=True)
    comunicazione_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    comunicazione_il = models.DateTimeField(null=True, blank=True)
    simulazione = models.ForeignKey(Simulazione, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    stato = models.CharField(max_length=12, choices=STATI, default='programmato')
    creato_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    creato_il = models.DateTimeField(auto_now_add=True)
    applicato_il = models.DateTimeField(null=True, blank=True)
    annullato_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['data_effettiva', 'id']


class ControlloGiornalieroMatrix(models.Model):
    """Una sola riga: il giorno dell'ultimo controllo, per applicare gli spostamenti una volta sola."""
    ultimo_controllo = models.DateField(null=True, blank=True)

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(pk=1)[0]
