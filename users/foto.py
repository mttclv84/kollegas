"""Foto del profilo (Mapping), 17/12/2026: caricata dal "+" accanto alla foto."""
from io import BytesIO

from django.core.files.base import ContentFile
from django.shortcuts import get_object_or_404
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AuditLog, User
from .negozio import negozio_attivo_id

MAX_BYTE = 10 * 1024 * 1024


def riduci(dati, lato=400):
    """JPEG di al massimo `lato` pixel (~25 KB): nel database bastano per Mapping e Matrix."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(BytesIO(dati)))
    if im.mode in ('RGBA', 'LA', 'P'):
        im = im.convert('RGBA')
        fondo = Image.new('RGB', im.size, 'white')
        fondo.paste(im, mask=im.split()[-1])
        im = fondo
    im = im.convert('RGB')
    im.thumbnail((lato, lato))
    out = BytesIO()
    im.save(out, 'JPEG', quality=85, optimize=True)
    return out.getvalue()


def puo_cambiare_foto(user, persona):
    """Come il commento del Mapping: Admin, HO e il profilo Store per le persone del suo negozio."""
    if getattr(user, 'visualizzato_da', None) or user.sola_lettura:
        return False
    if user.livello_accesso in ('admin', 'ho'):
        return True
    return user.livello_accesso == 'store' and persona.store_id and persona.store_id == negozio_attivo_id(user)


class FotoUtenteView(APIView):
    """POST /users/<id>/foto/ (file) — mette o sostituisce la foto. DELETE — la toglie."""
    parser_classes = [MultiPartParser]

    def post(self, request, pk):
        persona = get_object_or_404(User, pk=pk)
        if not puo_cambiare_foto(request.user, persona):
            return Response({'detail': 'Non puoi cambiare la foto di questa persona.'}, status=403)
        file = request.FILES.get('foto')
        if not file:
            return Response({'detail': 'Scegli una foto.'}, status=400)
        if file.size > MAX_BYTE:
            return Response({'detail': 'Foto troppo grande (massimo 10 MB).'}, status=400)
        try:
            dati = riduci(file.read())
        except Exception:
            return Response({'detail': 'File non valido: usa una foto JPG o PNG.'}, status=400)
        vecchia = persona.foto.name if persona.foto else None
        persona.foto.save(f'mapping_{persona.id}.jpg', ContentFile(dati), save=False)
        persona.save(update_fields=['foto'])
        if vecchia and vecchia != persona.foto.name:
            persona.foto.storage.delete(vecchia)
        AuditLog.objects.create(actor=request.user, azione='modifica', target_tipo='utente', target_id=persona.id,
                                target_repr=str(persona), dettaglio='Foto del profilo cambiata')
        return Response({'foto': persona.foto.url})

    def delete(self, request, pk):
        persona = get_object_or_404(User, pk=pk)
        if not puo_cambiare_foto(request.user, persona):
            return Response({'detail': 'Non puoi cambiare la foto di questa persona.'}, status=403)
        if persona.foto:
            persona.foto.delete(save=False)
            persona.foto = None
            persona.save(update_fields=['foto'])
            AuditLog.objects.create(actor=request.user, azione='modifica', target_tipo='utente', target_id=persona.id,
                                    target_repr=str(persona), dettaglio='Foto del profilo tolta')
        return Response(status=204)
