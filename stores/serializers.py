from rest_framework import serializers
from .models import Store, StoreCluster, Area


class StoreClusterSerializer(serializers.ModelSerializer):
    class Meta:
        model = StoreCluster
        fields = ['store_managers', 'assistant_managers', 'department_managers', 'team_managers', 'visual_managers', 'updated_at']
        read_only_fields = ['updated_at']


class PasswordPortaleNascostaMixin:
    """La password del portale negozio è visibile solo ad Admin e HO (come il popup
    'Visualizza password' in Gestione Account); per gli altri utenti non viene inviata."""
    LIVELLI_PASSWORD = ('admin', 'ho')

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        if not request or getattr(request.user, 'livello_accesso', None) not in self.LIVELLI_PASSWORD:
            data.pop('portale_password', None)
        return data


class StoreSerializer(PasswordPortaleNascostaMixin, serializers.ModelSerializer):
    cluster = StoreClusterSerializer(read_only=True)
    collaboratori_count = serializers.SerializerMethodField()

    class Meta:
        model = Store
        fields = ['id', 'codice_store', 'nome', 'comune', 'provincia', 'indirizzo', 'email_store', 'portale_password', 'is_active', 'cluster', 'collaboratori_count', 'created_at']
        read_only_fields = ['created_at']

    def get_collaboratori_count(self, obj):
        return obj.collaboratori.filter(is_active=True).count()


class StoreListSerializer(PasswordPortaleNascostaMixin, serializers.ModelSerializer):
    collaboratori_count = serializers.SerializerMethodField()

    class Meta:
        model = Store
        fields = ['id', 'codice_store', 'nome', 'comune', 'provincia', 'email_store', 'portale_password', 'is_active', 'collaboratori_count']

    def get_collaboratori_count(self, obj):
        return obj.collaboratori.filter(is_active=True).count()

    def to_representation(self, instance):
        """Solo per l'Admin (Gestione Store): i due profili di accesso del negozio,
        il profilo Store e il People&Culture sm<codice>, per gestirli dallo stesso posto."""
        data = super().to_representation(instance)
        request = self.context.get('request')
        if request and getattr(request.user, 'livello_accesso', None) == 'admin':
            from users.models import User
            from users.negozio import e_profilo_del_negozio
            profilo_store = next((u for u in User.objects.filter(livello_accesso='store', store=instance, is_active=True)
                                  .select_related('store') if e_profilo_del_negozio(u)), None)
            codice = (instance.codice_store or '').strip()
            sm = User.objects.filter(email__iexact=f'sm{codice}@primark.it', livello_accesso='pc').first() if codice else None
            data['profilo_store'] = {'id': profilo_store.id, 'email': profilo_store.email} if profilo_store else None
            data['profilo_sm'] = {'id': sm.id, 'email': sm.email, 'attivo': sm.is_active} if sm else None
        return data


class AreaSerializer(serializers.ModelSerializer):
    store_ids = serializers.PrimaryKeyRelatedField(
        queryset=Store.objects.filter(is_active=True), many=True, source='stores', required=False
    )
    store_details = serializers.SerializerMethodField()

    class Meta:
        model = Area
        fields = ['id', 'numero', 'area_manager_retail', 'area_bp', 'store_ids', 'store_details']

    def get_store_details(self, obj):
        return [{'id': s.id, 'nome': s.nome, 'codice_store': s.codice_store} for s in obj.stores.order_by('codice_store')]

    def update(self, instance, validated_data):
        stores = validated_data.pop('stores', None)
        for attr, val in validated_data.items():
            setattr(instance, attr, val)
        instance.save()
        if stores is not None:
            instance.stores.set(stores)
        return instance
