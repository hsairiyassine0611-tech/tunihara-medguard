"""Adaptateur Django pour les vrais modèles de backend/tunisovereign_core/models.py.

Modèles utilisés : Clinic.code, Medication.code,
MedicationStock(quantity_on_hand, avg_daily_dispensation_14d),
DispensationEvent(timestamp, units_dispensed, stock_after, ingestion_protocol).
"""
from django.apps import apps
from django.db import transaction

from .ingest import UnknownClinic, UnknownMedication, UnknownStock


def _model(name: str):
    """Trouve un modèle par son nom de classe, quelle que soit l'app."""
    matches = [m for m in apps.get_models() if m.__name__ == name]
    if not matches:
        raise LookupError(f"Modèle '{name}' introuvable : vérifie INSTALLED_APPS.")
    return matches[0]


class DjangoRepository:
    def _clinic(self, code):
        Clinic = _model("Clinic")
        try:
            return Clinic.objects.get(code=code)
        except Clinic.DoesNotExist:
            raise UnknownClinic(code)

    def _medication(self, code):
        Medication = _model("Medication")
        try:
            return Medication.objects.get(code=code)
        except Medication.DoesNotExist:
            raise UnknownMedication(code)

    def record_dispensation(self, clinic_code, medication_code, units, occurred_at):
        """Une transaction : verrouille le stock, calcule stock_after, crée l'événement."""
        Stock, Event = _model("MedicationStock"), _model("DispensationEvent")
        with transaction.atomic():
            clinic = self._clinic(clinic_code)
            medication = self._medication(medication_code)
            try:
                stock = Stock.objects.select_for_update().get(clinic=clinic, medication=medication)
            except Stock.DoesNotExist:
                raise UnknownStock(f"{clinic_code}/{medication_code}")
            # Choix validé : un dépassement est accepté, units_dispensed reste tel que reçu,
            # le stock s'arrête à 0 (jamais négatif).
            stock_after = max(0, stock.quantity_on_hand - units)
            Event.objects.create(
                clinic=clinic, medication=medication, timestamp=occurred_at,
                units_dispensed=units, stock_after=stock_after,
                ingestion_protocol=Event.Protocol.GRPC,
            )
            stock.quantity_on_hand = stock_after
            stock.save(update_fields=["quantity_on_hand", "updated_at"])
        return stock_after

    def get_stock_snapshot(self, clinic_code, medication_code):
        Stock = _model("MedicationStock")
        clinic = self._clinic(clinic_code)
        medication = self._medication(medication_code)
        try:
            stock = Stock.objects.get(clinic=clinic, medication=medication)
        except Stock.DoesNotExist:
            raise UnknownStock(f"{clinic_code}/{medication_code}")
        return stock.quantity_on_hand, stock.avg_daily_dispensation_14d

    def list_codes(self):
        """Codes existants (pour le simulateur --from-db)."""
        Clinic, Medication = _model("Clinic"), _model("Medication")
        return (list(Clinic.objects.values_list("code", flat=True)),
                list(Medication.objects.values_list("code", flat=True)))
