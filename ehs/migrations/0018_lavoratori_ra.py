"""Formazione Lavoratori per i Retail Assistant (decisione 10/12/2026):
Generale (4h, senza scadenza), Specifica rischio basso / medio / alto (5 anni).
Obblighi: Retail Assistant -> Generale + Rischio basso; mansione Stockroom -> Rischio medio.
Nuove mansioni: Tills, D11."""
from django.db import migrations

CINQUE_ANNI = 5 * 365
CORSI = [
    ('LAV_GENERALE', 'Lavoratori - Formazione generale', 4, None, None),
    ('LAV_RISCHIO_BASSO', 'Lavoratori - Rischio basso', 4, CINQUE_ANNI, 6),
    ('LAV_RISCHIO_MEDIO', 'Lavoratori - Rischio medio', 8, CINQUE_ANNI, 6),
    ('LAV_RISCHIO_ALTO', 'Lavoratori - Rischio alto', 12, CINQUE_ANNI, 6),
]


def avanti(apps, schema_editor):
    Corso = apps.get_model('ehs', 'EHSCorso')
    Mansione = apps.get_model('ehs', 'EHSMansione')
    Obbligo = apps.get_model('ehs', 'EHSObbligo')
    Role = apps.get_model('users', 'Role')
    corsi = {}
    for codice, nome, ore, scadenza, ore_agg in CORSI:
        corsi[codice], _ = Corso.objects.get_or_create(codice=codice, defaults={
            'nome': nome, 'durata_ore': ore, 'scadenza_giorni': scadenza, 'ore_aggiornamento': ore_agg})
    for nome in ('Tills', 'D11'):
        Mansione.objects.get_or_create(nome=nome)
    ra, _ = Role.objects.get_or_create(nome='Retail Assistant')
    for codice in ('LAV_GENERALE', 'LAV_RISCHIO_BASSO'):
        Obbligo.objects.get_or_create(corso=corsi[codice], ruolo=ra, mansione=None)
    stock = Mansione.objects.filter(nome='Stockroom').first()
    if stock:
        Obbligo.objects.get_or_create(corso=corsi['LAV_RISCHIO_MEDIO'], ruolo=None, mansione=stock)


class Migration(migrations.Migration):
    dependencies = [('ehs', '0017_richiesta_inserimento'), ('users', '0028_user_profilo_ra')]
    operations = [migrations.RunPython(avanti, migrations.RunPython.noop)]
