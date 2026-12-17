"""Foto del mapping dal file "Mapping Manager" (.xlsm), 17/12/2026.

Le foto sono immagini "nella cella" di Excel (rich value): la cella ha l'attributo vm, che porta
all'immagine attraverso metadata.xml → rdrichvalue.xml → richValueRel.xml. Il nome della persona
è il primo testo sotto la foto nella stessa colonna (saltando U/D, VACANCY e simili)."""
import re
import unicodedata
import zipfile
from xml.etree import ElementTree as ET

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
      'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
      'rel': 'http://schemas.openxmlformats.org/package/2006/relationships',
      'rd': 'http://schemas.microsoft.com/office/spreadsheetml/2017/richdata',
      'rd2': 'http://schemas.microsoft.com/office/spreadsheetml/2017/richdata2',
      'rvrel': 'http://schemas.microsoft.com/office/spreadsheetml/2022/richvaluerel',
      'xlrd': 'http://schemas.microsoft.com/office/spreadsheetml/2017/richdata'}
NON_NOMI = {'U', 'D', 'VACANCY', 'SURPLUS', 'LONG ABSENCE', 'VM', 'TOT', 'NOME', 'RUOLO'}
RIGHE_SOTTO = 9


def normalizza(testo):
    t = unicodedata.normalize('NFKD', str(testo or '')).encode('ascii', 'ignore').decode().lower()
    return ' '.join(re.sub(r"[^a-z ]", ' ', t).split())


def _col_riga(ref):
    m = re.match(r'([A-Z]+)(\d+)', ref)
    col = 0
    for ch in m.group(1):
        col = col * 26 + ord(ch) - 64
    return col, int(m.group(2))


def leggi_foto(percorso, solo_fogli=None):
    """[{foglio, cella, nome, immagine: bytes, estensione}] per ogni foto con un nome sotto."""
    z = zipfile.ZipFile(percorso)
    leggi = lambda n: ET.fromstring(z.read(n))  # noqa: E731
    # vm (1-based) → indice del rich value
    meta = leggi('xl/metadata.xml')
    future = [int(b.find('.//xlrd:rvb', NS).get('i')) for b in meta.find('m:futureMetadata', NS).findall('m:bk', NS)]
    value_md = [int(b.find('m:rc', NS).get('v')) for b in meta.find('m:valueMetadata', NS).findall('m:bk', NS)]
    # rich value → indice della relazione immagine (primo valore)
    rv = [int(r.find('rd:v', NS).text) for r in leggi('xl/richData/rdrichvalue.xml').findall('rd:rv', NS)]
    rel_ids = [e.get('{%s}id' % NS['r']) for e in leggi('xl/richData/richValueRel.xml')]
    rels = {e.get('Id'): e.get('Target') for e in leggi('xl/richData/_rels/richValueRel.xml.rels')}
    # nomi dei fogli → file
    wb = leggi('xl/workbook.xml')
    wb_rels = {e.get('Id'): e.get('Target') for e in leggi('xl/_rels/workbook.xml.rels')}
    shared = [''.join(t.text or '' for t in si.iter('{%s}t' % NS['m']))
              for si in leggi('xl/sharedStrings.xml').findall('m:si', NS)] if 'xl/sharedStrings.xml' in z.namelist() else []

    risultati = []
    for foglio in wb.find('m:sheets', NS):
        nome_foglio = foglio.get('name')
        if solo_fogli and not solo_fogli(nome_foglio):
            continue
        target = wb_rels[foglio.get('{%s}id' % NS['r'])].lstrip('/')
        file_foglio = target if target.startswith('xl/') else 'xl/' + target
        celle, foto = {}, []
        for c in leggi(file_foglio).iter('{%s}c' % NS['m']):
            ref = c.get('r')
            if c.get('vm'):
                foto.append((ref, int(c.get('vm'))))
                continue
            v = c.find('m:v', NS)
            if v is None:
                isv = c.find('m:is', NS)
                testo = ''.join(t.text or '' for t in isv.iter('{%s}t' % NS['m'])) if isv is not None else ''
            elif c.get('t') == 's':
                testo = shared[int(v.text)]
            elif c.get('t') in ('str', 'inlineStr'):
                testo = v.text or ''
            else:
                continue
            if testo.strip():
                celle[_col_riga(ref)] = testo.strip()
        for ref, vm in foto:
            try:
                indice_rv = future[value_md[vm - 1]]
                target_img = rels[rel_ids[rv[indice_rv]]]
            except (IndexError, KeyError):
                continue
            col, riga = _col_riga(ref)
            nome = None
            for r in range(riga + 1, riga + 1 + RIGHE_SOTTO):
                t = celle.get((col, r))
                if t and t.upper().strip() not in NON_NOMI and len(normalizza(t).split()) >= 2:
                    nome = t
                    break
            if not nome:
                continue
            percorso_img = 'xl/' + target_img.replace('../', '')
            risultati.append({'foglio': nome_foglio, 'cella': ref, 'nome': nome,
                              'immagine': z.read(percorso_img), 'estensione': percorso_img.rsplit('.', 1)[-1].lower()})
    return risultati
