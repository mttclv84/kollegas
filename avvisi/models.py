"""Campanella in alto (17/12/2026): avvisi da leggere o cose su cui intervenire.

Il bannerino accanto alla campanella lampeggia finché la persona non apre la campanella e vede
gli avvisi nuovi. Per ora gli avvisi li crea l'Admin a mano; gli automatismi useranno `crea_avviso`."""
from django.conf import settings
from django.db import models


class Avviso(models.Model):
    titolo = models.CharField(max_length=150)
    testo = models.TextField(blank=True)
    link = models.CharField(max_length=300, blank=True)  # pagina di Kollegas da aprire, es. /matrix
    # A chi: una persona sola, oppure i livelli indicati (vuoto = tutti).
    utente = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name='avvisi_personali')
    livelli = models.JSONField(default=list, blank=True)
    importante = models.BooleanField(default=False)
    creato_da = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    creato_il = models.DateTimeField(auto_now_add=True)
    scade_il = models.DateField(null=True, blank=True)
    attivo = models.BooleanField(default=True)

    class Meta:
        ordering = ['-creato_il']

    def __str__(self):
        return self.titolo


class AvvisoVisto(models.Model):
    avviso = models.ForeignKey(Avviso, on_delete=models.CASCADE, related_name='visti')
    utente = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    visto_il = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['avviso', 'utente'], name='avviso_visto_una_volta')]
