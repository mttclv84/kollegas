"""Dal testo scritto nel pannello all'email HTML.

Sintassi semplice, con i pulsanti della barra:
  **grassetto**   [testo del link](https://...)   righe che iniziano con "- " = elenco puntato
  {nome} e {cognome} vengono sostituiti con quelli del destinatario.
Tutto il resto è testo: l'HTML scritto a mano viene mostrato così com'è (escape), mai eseguito."""
import html
import re

from django.conf import settings

GRASSETTO = re.compile(r'\*\*(.+?)\*\*')
LINK = re.compile(r'\[([^\]]+)\]\((https?://[^\s)]+)\)')
URL_NUDO = re.compile(r'(?<!["\'>=])(https?://[^\s<]+)')

# Palette Kollegas (dal logo): azzurro, blu, viola, rosa.
COLORE = '#3D4BFF'          # link e pulsante
AZZURRO, BLU, VIOLA, ROSA = '#12B0DC', '#5B5BF5', '#8E3FD6', '#F87DF5'
SFUMATURA_TESTATA = f'linear-gradient(120deg,{AZZURRO} 0%,{BLU} 55%,{VIOLA} 100%)'
SFONDO = '#F6F4FC'          # per i programmi di posta che non mostrano le sfumature
SFUMATURA_SFONDO = 'linear-gradient(160deg,#FDF2FA 0%,#F6F4FC 50%,#EEF7FD 100%)'
LOGO = '/email-logo.png'    # servito dal frontend (frontend/public)


def personalizza(testo, nome='', cognome=''):
    return testo.replace('{nome}', nome or '').replace('{cognome}', cognome or '')


def _riga(t):
    t = html.escape(t, quote=True)
    t = GRASSETTO.sub(r'<strong>\1</strong>', t)
    segnaposti = []

    def _link(m):
        segnaposti.append(f'<a href="{m.group(2)}" style="color:{COLORE}">{m.group(1)}</a>')
        return f'\x00{len(segnaposti) - 1}\x00'
    t = LINK.sub(_link, t)
    t = URL_NUDO.sub(lambda m: f'<a href="{m.group(1)}" style="color:{COLORE}">{m.group(1)}</a>', t)
    return re.sub(r'\x00(\d+)\x00', lambda m: segnaposti[int(m.group(1))], t)


def corpo_html(testo):
    """Paragrafi (righe vuote), a capo, elenchi puntati, grassetto e link."""
    blocchi, elenco, paragrafo = [], [], []

    def chiudi_paragrafo():
        if paragrafo:
            blocchi.append('<p style="margin:0 0 14px">' + '<br>'.join(paragrafo) + '</p>')
            paragrafo.clear()

    def chiudi_elenco():
        if elenco:
            blocchi.append('<ul style="margin:0 0 14px;padding-left:22px">' + ''.join(f'<li>{v}</li>' for v in elenco) + '</ul>')
            elenco.clear()

    for riga in testo.replace('\r\n', '\n').split('\n'):
        s = riga.strip()
        if s.startswith(('- ', '• ')):
            chiudi_paragrafo()
            elenco.append(_riga(s[2:]))
        elif not s:
            chiudi_paragrafo()
            chiudi_elenco()
        else:
            chiudi_elenco()
            paragrafo.append(_riga(s))
    chiudi_paragrafo()
    chiudi_elenco()
    return ''.join(blocchi)


def corpo_testo(testo):
    """Versione solo testo (per i programmi di posta che non mostrano l'HTML)."""
    t = LINK.sub(r'\1 (\2)', testo)
    return GRASSETTO.sub(r'\1', t)


def pagina_html(oggetto, testo):
    """L'email completa: testata con la sfumatura Kollegas (azzurro, blu, viola) e il logo,
    sfondo rosa/azzurro chiarissimo, piede. Il colore pieno resta per i programmi senza sfumature."""
    url = getattr(settings, 'FRONTEND_URL', '').rstrip('/')
    accedi = (f'<p style="margin:22px 0 0"><a href="{url}" style="display:inline-block;background-color:{BLU};'
              f'background-image:{SFUMATURA_TESTATA};color:#fff;text-decoration:none;padding:10px 22px;'
              f'border-radius:999px;font-weight:600">Apri Kollegas</a></p>') if url else ''
    logo = (f'<img src="{url}{LOGO}" width="220" alt="Kollegas" style="display:block;width:220px;max-width:100%;'
            f'height:auto;border:0">') if url else f'<span style="font-size:24px;font-weight:700;color:{COLORE}">Kollegas</span>'
    return f"""<!DOCTYPE html><html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(oggetto)}</title></head>
<body style="margin:0;padding:0;background-color:{SFONDO};background-image:{SFUMATURA_SFONDO};font-family:Segoe UI,Arial,sans-serif;color:#1F2937">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="{SFONDO}" style="background-color:{SFONDO};background-image:{SFUMATURA_SFONDO};padding:28px 12px"><tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#fff;border-radius:14px;overflow:hidden;box-shadow:0 4px 18px rgba(91,91,245,.12)">
<tr><td align="center" bgcolor="{BLU}" style="background-color:{BLU};background-image:{SFUMATURA_TESTATA};padding:22px 24px">
<table role="presentation" cellpadding="0" cellspacing="0"><tr><td bgcolor="#ffffff" style="background:#fff;border-radius:12px;padding:12px 20px">{logo}</td></tr></table>
</td></tr>
<tr><td style="height:4px;line-height:4px;font-size:0;background-color:{ROSA};background-image:linear-gradient(90deg,{ROSA},{AZZURRO})">&nbsp;</td></tr>
<tr><td style="padding:26px 28px;font-size:15px;line-height:1.6">{corpo_html(testo)}{accedi}</td></tr>
<tr><td style="padding:14px 28px;background:#F8F7FD;color:#6B7280;font-size:12px;border-top:1px solid #ECEAF7">Comunicazione inviata da Kollegas. Questo indirizzo non riceve risposte.</td></tr>
</table></td></tr></table></body></html>"""
