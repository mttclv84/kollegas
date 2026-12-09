"""File Excel della sezione Percorsi GWU RA-TM."""
import openpyxl
from django.http import HttpResponse
from django.utils import timezone
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .models import PercorsoGWU

FASI = {'ra': 'Fase RA', 'tm_training': 'TM in training', 'nominato': 'TM di ruolo', 'uscito': 'Uscito dal percorso',
        'futuro': 'Non ancora iniziato', 'da_decidere': 'Esito da inserire'}


def _intestazione(ws, colonne, larghezze=None):
    ws.append(colonne)
    for c in ws[1]:
        c.font = Font(bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor='1F3864')
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    ws.row_dimensions[1].height = 32
    for i, _ in enumerate(colonne, start=1):
        ws.column_dimensions[get_column_letter(i)].width = (larghezze or {}).get(i, 16)
    ws.freeze_panes = 'C2'


def _risposta(wb, nome):
    risposta = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    risposta['Content-Disposition'] = f'attachment; filename="{nome}.xlsx"'
    wb.save(risposta)
    return risposta


def _d(data):
    return data.strftime('%d/%m/%Y') if data else ''


def _si_no(v):
    return '' if v is None else ('Si' if v else 'No')


def _store(s):
    return f'{s.codice_store} {s.nome}'.strip() if s else ''


def excel_feedback(percorsi, nome):
    """Lista da girare ai negozi: chi è a 40 giorni dalla nomina, con la colonna Esito da compilare."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Richiesta esiti'
    colonne = ['Store', 'Cognome', 'Nome', 'Ruolo', 'INT/EST', 'Edizione', 'Start', 'Fase attuale',
               'Data nomina TM di ruolo', 'ESITO (Positivo / Negativo / Dimesso)', 'Note del negozio']
    _intestazione(ws, colonne, {1: 24, 2: 18, 3: 18, 10: 26, 11: 40})
    oggi = timezone.localdate()
    for p in percorsi:
        ws.append([_store(p.store_partenza), p.cognome, p.nome, p.ruolo_target, p.provenienza, p.edizione,
                   _d(p.data_start), FASI.get(p.fase(oggi), ''), _d(p.data_nomina), '', ''])
    if percorsi:
        scelta = DataValidation(type='list', formula1='"Positivo,Negativo,Dimesso"', allow_blank=True)
        ws.add_data_validation(scelta)
        scelta.add(f'J2:J{len(percorsi) + 1}')
        evidenzia = PatternFill('solid', fgColor='FFF2CC')
        for riga in ws.iter_rows(min_row=2, min_col=10, max_col=11):
            for c in riga:
                c.fill = evidenzia
    return _risposta(wb, nome)


def excel_percorsi(qs, nome):
    """L'elenco completo, con le stesse colonne del file di monitoring di P&C."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'GWU RA TM_MONITORING'
    colonne = ['FY', 'Edizione', 'Nome', 'Cognome', 'Ruolo', 'M/F', 'INT/EST', 'Città di origine',
               'Città di residenza', 'Store di partenza', 'Start', 'RA', 'TM in training', 'Fase attuale',
               'Preferenza territoriale', 'Store di destinazione', 'NSO', 'Data nomina', 'Scadenza trasferimento',
               'Conferma trasferimento', 'Conferma TI', 'Rinuncia conferma TI', 'Attivo dopo nomina',
               'Data leavers', 'Seniority TM ruolo (mesi)', 'Note', 'Profilo Kollegas']
    _intestazione(ws, colonne, {10: 22, 15: 22, 16: 22, 26: 40})
    oggi = timezone.localdate()
    esiti = dict(PercorsoGWU.ESITO_CHOICES)
    for p in qs:
        preferenza = p.get_preferenza_territoriale_display() if p.preferenza_territoriale else ''
        if p.preferenza_flessibile:
            preferenza = f'{preferenza} (flessibile)'.strip()
        if p.preferenza_note:
            preferenza = f'{preferenza} - {p.preferenza_note}'.strip(' -')
        profilo = '' if not p.utente_id else ('Attivo' if p.utente.is_active else 'Disattivato')
        ws.append([p.fy, p.edizione, p.nome, p.cognome, p.ruolo_target, p.sesso, p.provenienza, p.citta_origine,
                   p.citta_residenza, _store(p.store_partenza), _d(p.data_start), esiti.get(p.esito_ra, ''),
                   esiti.get(p.esito_tm_training, ''), FASI.get(p.fase(oggi), ''), preferenza,
                   _store(p.store_destinazione), _si_no(p.nso), _d(p.data_nomina), _d(p.scadenza_trasferimento),
                   p.get_conferma_trasferimento_display() if p.conferma_trasferimento else '',
                   p.get_conferma_ti_display() if p.conferma_ti else '', _si_no(p.rinuncia_ti),
                   _si_no(p.attivo_dopo_nomina), _d(p.data_uscita), p.seniority_mesi(oggi), p.note, profilo])
    return _risposta(wb, nome)
