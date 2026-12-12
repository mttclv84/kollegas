"""Comunicazioni email scritte dall'Admin e inviate a mano (12/12/2026).
Nessuna automazione: ogni invio parte solo con "Invia" e la conferma."""
from django.conf import settings
from django.db import models


class ModelloEmail(models.Model):
    """Email salvata da riusare (base per le future automazioni)."""
    nome = models.CharField(max_length=120)
    oggetto = models.CharField(max_length=200)
    corpo = models.TextField()
    creato_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    aggiornato_il = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['nome']

    def __str__(self):
        return self.nome


class InvioEmail(models.Model):
    STATI = [('in_corso', 'In corso'), ('completato', 'Completato'), ('errori', 'Completato con errori')]

    oggetto = models.CharField(max_length=200)
    corpo = models.TextField()
    filtri = models.JSONField(default=dict, blank=True)    # come sono stati scelti i destinatari
    test = models.BooleanField(default=False)               # email di prova a sé stessi
    inviato_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    inviato_il = models.DateTimeField(auto_now_add=True)
    stato = models.CharField(max_length=12, choices=STATI, default='in_corso')
    totale = models.PositiveIntegerField(default=0)
    inviati = models.PositiveIntegerField(default=0)
    falliti = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-inviato_il']


class DestinatarioInvio(models.Model):
    invio = models.ForeignKey(InvioEmail, on_delete=models.CASCADE, related_name='destinatari')
    utente = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    email = models.EmailField()
    nome = models.CharField(max_length=200, blank=True)
    esito = models.CharField(max_length=10, default='attesa')  # attesa | inviato | errore
    errore = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ['nome']
