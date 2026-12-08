"""Seed reproducible demo data: clinics, chronic medications, stocks, patients, prescriptions, one user per role.

Usage: python manage.py seed_medguard   (idempotent; demo users get DEMO_USER_PASSWORD from .env)
"""
import os
import random
from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from backend.tunisovereign_core.models import (
    Clinic,
    Medication,
    MedicationStock,
    Patient,
    Prescription,
    StakeholderUser,
    TherapeuticClass as TC,
)

CLINICS = [
    ("TUN-CNAM-01", "Polyclinique CNAM El Omrane", "Tunis", "CNAM_POLYCLINIC"),
    ("TUN-HR-02", "Hôpital Charles Nicolle", "Tunis", "REGIONAL_HOSPITAL"),
    ("ARI-CNAM-01", "Polyclinique CNAM Ariana", "Ariana", "CNAM_POLYCLINIC"),
    ("SFX-HR-01", "Hôpital Hédi Chaker", "Sfax", "REGIONAL_HOSPITAL"),
    ("SFX-CNAM-02", "Polyclinique CNAM Sfax", "Sfax", "CNAM_POLYCLINIC"),
    ("SOU-CNAM-01", "Polyclinique CNAM Sousse", "Sousse", "CNAM_POLYCLINIC"),
    ("KAS-HR-01", "Hôpital régional de Kasserine", "Kasserine", "REGIONAL_HOSPITAL"),
    ("SBZ-CSB-01", "Centre de santé de base Regueb", "Sidi_Bouzid", "BASIC_HEALTH_CENTER"),
    ("GAF-HR-01", "Hôpital régional de Gafsa", "Gafsa", "REGIONAL_HOSPITAL"),
    ("JEN-HR-01", "Hôpital régional de Jendouba", "Jendouba", "REGIONAL_HOSPITAL"),
    ("KAI-CNAM-01", "Polyclinique CNAM Kairouan", "Kairouan", "CNAM_POLYCLINIC"),
    ("TAT-HR-01", "Hôpital régional de Tataouine", "Tataouine", "REGIONAL_HOSPITAL"),
]

MEDICATIONS = [
    ("MET-850", "Metformine 850 mg", TC.DIABETES),
    ("INS-GLA", "Insuline glargine 100 UI/ml", TC.DIABETES),
    ("AML-5", "Amlodipine 5 mg", TC.HYPERTENSION),
    ("LOS-50", "Losartan 50 mg", TC.HYPERTENSION),
    ("ATO-20", "Atorvastatine 20 mg", TC.CARDIOLOGY),
    ("TAM-20", "Tamoxifène 20 mg", TC.ONCOLOGY),
    ("IMA-400", "Imatinib 400 mg", TC.ONCOLOGY),
    ("SAL-100", "Salbutamol 100 µg inhalateur", TC.RESPIRATORY),
]

DEMO_USERS = [
    ("pharmacien_tunis", StakeholderUser.Role.CLINIC_PHARMACIST, "Tunis", "TUN-CNAM-01", False),
    ("auditeur_sfax", StakeholderUser.Role.REGIONAL_AUDITOR, "Sfax", None, False),
    ("admin_national", StakeholderUser.Role.NATIONAL_ADMIN, "Tunis", None, True),
    ("agent_service", StakeholderUser.Role.AGENT_SERVICE, "Tunis", None, False),
]


class Command(BaseCommand):
    help = "Seed reproducible Tunihara-MedGuard demo data."

    @transaction.atomic
    def handle(self, *args, **options):
        password = os.environ.get("DEMO_USER_PASSWORD")
        if not password:
            raise CommandError("Set DEMO_USER_PASSWORD in .env before seeding.")
        rng = random.Random(42)

        clinics = {}
        for code, name, gov, ctype in CLINICS:
            clinics[code], _ = Clinic.objects.get_or_create(
                code=code, defaults={"name": name, "governorate": gov, "clinic_type": ctype}
            )

        meds = {}
        for code, dci, tclass in MEDICATIONS:
            meds[code], _ = Medication.objects.get_or_create(
                code=code, defaults={"dci_name": dci, "therapeutic_class": tclass}
            )

        for clinic in clinics.values():
            for med in meds.values():
                avg = rng.uniform(8, 40)
                MedicationStock.objects.get_or_create(
                    clinic=clinic, medication=med,
                    defaults={
                        "quantity_on_hand": int(avg * rng.uniform(6, 30)),
                        "daily_quota_limit": int(avg * 1.5),
                        "avg_daily_dispensation_14d": round(avg, 1),
                    },
                )

        med_by_class = {}
        for med in meds.values():
            med_by_class.setdefault(med.therapeutic_class, []).append(med)
        today = date.today()
        for i in range(60):
            clinic = rng.choice(list(clinics.values()))
            condition = rng.choice(list(med_by_class))
            patient, created = Patient.objects.get_or_create(
                cnam_id_hash=Patient.hash_cnam_id(f"CNAM-DEMO-{i:05d}"),
                defaults={"governorate": clinic.governorate, "chronic_condition": condition,
                          "registered_clinic": clinic},
            )
            if created:
                issued = today - timedelta(days=rng.randint(0, 60))
                Prescription.objects.create(
                    patient=patient, medication=rng.choice(med_by_class[condition]), prescriber_clinic=clinic,
                    daily_dose_units=rng.choice([1, 2, 3]), issued_at=issued, valid_until=issued + timedelta(days=90),
                )

        for username, role, gov, clinic_code, is_staff in DEMO_USERS:
            user, created = StakeholderUser.objects.get_or_create(
                username=username,
                defaults={"role": role, "governorate": gov, "clinic": clinics.get(clinic_code), "is_staff": is_staff},
            )
            if created:
                user.set_password(password)
            user.is_superuser = is_staff  # staff without permissions would see an empty Django admin
            user.save()

        self.stdout.write(self.style.SUCCESS(
            f"Seeded {Clinic.objects.count()} clinics, {Medication.objects.count()} medications, "
            f"{MedicationStock.objects.count()} stocks, {Patient.objects.count()} patients, "
            f"{StakeholderUser.objects.count()} users."
        ))
