"""Il corso "Lavora a caldo" si chiama "Hot works" (02/12/2026)."""
from django.db import migrations


def rinomina(apps, schema_editor):
    apps.get_model('ehs', 'EHSCorso').objects.filter(codice='LAVORA_CALDO').update(nome='Hot works')


def ripristina(apps, schema_editor):
    apps.get_model('ehs', 'EHSCorso').objects.filter(codice='LAVORA_CALDO').update(nome='Lavora a caldo')


class Migration(migrations.Migration):

    dependencies = [
        ('ehs', '0015_antincendio_primo_soccorso'),
    ]

    operations = [
        migrations.RunPython(rinomina, ripristina),
    ]
