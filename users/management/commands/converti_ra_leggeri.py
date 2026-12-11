"""I Retail Assistant con profilo normale (Base) diventano RA "leggeri" (decisione 11/12/2026):
compaiono nella pagina Retail Assistant e non più in Gestione Account. Senza --applica è una prova."""
from django.core.management.base import BaseCommand
from django.db import transaction

from users.models import User


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--applica', action='store_true')

    def handle(self, *args, **opt):
        qs = (User.objects.filter(ruolo__nome='Retail Assistant', profilo_ra=False, livello_accesso='base')
              .select_related('store').order_by('store__nome', 'cognome'))
        altri = User.objects.filter(ruolo__nome='Retail Assistant', profilo_ra=False).exclude(livello_accesso='base')
        for u in qs:
            self.stdout.write(f"  {u.store.nome if u.store else '-'} | {u.cognome} {u.nome} | {'attivo' if u.is_active else 'disattivato'}")
        for u in altri:
            self.stdout.write(self.style.WARNING(f'  NON convertito (livello {u.livello_accesso}): {u.cognome} {u.nome}'))
        self.stdout.write(f'Da convertire: {qs.count()} (attivi {qs.filter(is_active=True).count()})')
        if opt['applica']:
            with transaction.atomic():
                n = qs.update(profilo_ra=True)
            self.stdout.write(self.style.SUCCESS(f'Convertiti: {n}'))
        else:
            self.stdout.write(self.style.SUCCESS('PROVA - nessuna modifica (usa --applica)'))
