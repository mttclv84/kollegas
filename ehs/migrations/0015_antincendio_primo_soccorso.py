"""Antincendio e Primo Soccorso nel Panel EHS (02/12/2026).

Decisioni: li deve avere solo chi è nominato addetto (mansioni "Addetto Antincendio" e
"Addetto Primo Soccorso"); Antincendio è un corso unico (Rischio 2 e 3 valgono entrambi,
il livello resta nella nota della formazione). Validità: Antincendio 5 anni (aggiornamento
5 ore), Primo Soccorso 3 anni (aggiornamento 4 ore). Un corso con lo stesso codice o nome
già creato in Kollegas viene riusato, non duplicato."""
from django.db import migrations

CORSI = [
    # codice, nome, ore, scadenza_giorni, ore_aggiornamento, mansione
    ('ANTINCENDIO', 'Antincendio', 8, 1825, 5, 'Addetto Antincendio'),
    ('PRIMO_SOCCORSO', 'Primo soccorso', 12, 1095, 4, 'Addetto Primo Soccorso'),
]


def seed(apps, schema_editor):
    EHSCorso = apps.get_model('ehs', 'EHSCorso')
    EHSMansione = apps.get_model('ehs', 'EHSMansione')
    EHSObbligo = apps.get_model('ehs', 'EHSObbligo')
    for codice, nome, ore, giorni, ore_agg, nome_mansione in CORSI:
        corso = (EHSCorso.objects.filter(codice=codice).first()
                 or EHSCorso.objects.filter(nome__iexact=nome).first())
        if corso is None:
            corso = EHSCorso.objects.create(codice=codice, nome=nome, durata_ore=ore, scadenza_giorni=giorni,
                                            ore_aggiornamento=ore_agg)
        mansione, _ = EHSMansione.objects.get_or_create(nome=nome_mansione)
        EHSObbligo.objects.get_or_create(corso=corso, mansione=mansione)


class Migration(migrations.Migration):

    dependencies = [
        ('ehs', '0014_archivio_documenti'),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
