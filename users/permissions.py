from rest_framework.permissions import BasePermission

from .negozio import negozio_attivo_id, opera_per_negozio


class IsAdmin(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso == 'admin'


class IsAdminOrHO(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso in ('admin', 'ho')


class IsAdminOrHOOrArea(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso in ('admin', 'ho', 'area')


# Le tre classi seguenti includono anche 'admin_ehs': un livello con le stesse
# autorizzazioni di Admin ovunque TRANNE che sul menù Gestione (bloccato) e su
# Richieste di Modifica (nascosto) — per questo NON vengono usate al posto delle
# tre precedenti negli endpoint di Gestione/Richieste di Modifica, solo altrove.
class IsAdminEHS(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso in ('admin', 'admin_ehs')


class IsAdminOrHOEHS(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso in ('admin', 'admin_ehs', 'ho')


class IsAdminOrHOOrAreaEHS(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.livello_accesso in ('admin', 'admin_ehs', 'ho', 'area')


class IsStore(BasePermission):
    """Store e People&Culture (che lavora come lo Store del negozio scelto)."""
    def has_permission(self, request, view):
        return request.user.is_authenticated and opera_per_negozio(request.user)


class CanManageUsers(BasePermission):
    """Admin e HO possono gestire tutti gli utenti; Store e P&C solo quelli del negozio attivo."""
    def has_permission(self, request, view):
        return request.user.is_authenticated and (
            request.user.livello_accesso in ('admin', 'ho') or opera_per_negozio(request.user))

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.livello_accesso in ('admin', 'ho'):
            return True
        if opera_per_negozio(user):
            return obj.store_id is not None and obj.store_id == negozio_attivo_id(user)
        return False
