from django.apps import AppConfig


class UsersConfig(AppConfig):
    name = 'users'

    def ready(self):
        from . import audit_modifiche  # noqa: F401 — registra i segnali per il "prima → dopo" dell'Audit Log
