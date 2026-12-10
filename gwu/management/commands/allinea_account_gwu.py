"""Allinea gli account Kollegas ai percorsi GWU RA-TM (regola decisa con l'utente il 10/12/2026).

- Chi è in un percorso APERTO (dall'inizio fino al trasferimento nel negozio di destinazione)
  deve avere un account Kollegas attivo: se è disattivato si riattiva; se non c'è si crea
  (livello Base, ruolo GWU RA-TM, email <matricola>@kollegas.it).
- Chi ha il percorso chiuso (uscito, o nominato e già trasferito) resta com'è: i vecchi,
  dimessi, usciti stanno nei disattivati e si consultano da Storico GWU.
- Poi partono gli automatismi dovuti (ruolo, trasferimento).

Uso: manage.py allinea_account_gwu [--applica]   (senza --applica è solo una prova)"""
from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from gwu.models import PercorsoGWU
from gwu.services import RUOLO_PERCORSO, applica_automatismi, attiva_se_in_percorso
from gwu.views import crea_profilo, prossima_matricola
from users.models import Role


class Command(BaseCommand):
    help = 'Account attivi per tutti i percorsi GWU aperti. Senza --applica è solo una prova.'

    def add_arguments(self, parser):
        parser.add_argument('--applica', action='store_true')

    def handle(self, *args, **opt):
        oggi = timezone.localdate()
        conta, righe = Counter(), []
        ruolo = Role.objects.get_or_create(nome=RUOLO_PERCORSO)[0]
        matricola = int(prossima_matricola())
        with transaction.atomic():
            percorsi = PercorsoGWU.objects.select_related('utente', 'utente__ruolo', 'utente__store',
                                                          'store_partenza', 'store_destinazione')
            for p in percorsi:
                if not p.aperto(oggi):
                    conta['percorsi chiusi (lasciati come sono)'] += 1
                    continue
                fase = p.fase(oggi)
                if p.utente is None:
                    p.utente = crea_profilo(p.cognome, p.nome, p.sesso, p.store_partenza,
                                            codice=str(matricola).zfill(5), ruolo=ruolo)
                    matricola += 1
                    p.save(update_fields=['utente', 'updated_at'])
                    conta[f'account creati attivi ({fase})'] += 1
                    righe.append(f'{p.cognome} {p.nome} ({p.edizione}, {fase}): account creato')
                elif attiva_se_in_percorso(p, oggi):
                    conta[f'account riattivati ({fase})'] += 1
                    righe.append(f'{p.cognome} {p.nome} ({p.edizione}, {fase}): riattivato')
                else:
                    conta['già attivi'] += 1
                for azione in applica_automatismi(p, oggi):
                    conta[f'automatismo: {azione}'] += 1
                    righe.append(f'{p.cognome} {p.nome}: {azione}')
            if not opt['applica']:
                transaction.set_rollback(True)

        self.stdout.write(self.style.SUCCESS('APPLICATO') if opt['applica'] else self.style.WARNING('PROVA: nulla salvato'))
        for k, v in sorted(conta.items()):
            self.stdout.write(f'  {k}: {v}')
        if righe:
            self.stdout.write(f'\nDettagli ({len(righe)}):')
            for r in righe:
                self.stdout.write(f'  - {r}')
