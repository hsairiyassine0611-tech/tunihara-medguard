# Diagramme de classes — Tunihara-MedGuard (Track 5)

Correspond exactement à `backend/tunisovereign_core/models.py` (migration `0001_initial`).
Export PNG généré dans `docs/uml/class-diagram.png`.

```mermaid
classDiagram
    direction LR

    class StakeholderUser {
        <<AbstractUser>>
        +int id ~PK~
        +Role role
        +Governorate governorate ~index~
        +str? wallet_address
        +str preferred_dialect
    }
    class Clinic {
        +UUID id ~PK~
        +str code ~unique~
        +str name
        +Governorate governorate ~index~
        +ClinicType clinic_type
        +str contract_address
        +datetime created_at
    }
    class Medication {
        +int id ~PK~
        +str code ~unique~
        +str dci_name
        +TherapeuticClass therapeutic_class ~index~
        +str unit
        +bool is_cnam_reimbursed
    }
    class MedicationStock {
        +int id ~PK~
        +int quantity_on_hand
        +int daily_quota_limit
        +float avg_daily_dispensation_14d
        +datetime updated_at
        +runway_days() float?
    }
    class Patient {
        +int id ~PK~
        +str cnam_id_hash ~unique, SHA-256~
        +Governorate governorate ~index~
        +TherapeuticClass chronic_condition
        +hash_cnam_id(raw)$ str
    }
    class Prescription {
        +int id ~PK~
        +float daily_dose_units
        +date issued_at
        +date valid_until
    }
    class DispensationEvent {
        +int id ~PK~
        +datetime timestamp ~index~
        +int units_dispensed
        +int stock_after
        +Protocol ingestion_protocol
    }
    class AnomalyAndForecastEvent {
        +int id ~PK~
        +datetime detected_at
        +AnomalyType anomaly_type
        +Severity severity
        +float z_score
        +float isolation_forest_score
        +float? stock_runway_days
        +float forecasted_deficit_24h
    }
    class AgentLoopExecution {
        +int id ~PK~
        +str thread_id ~index~
        +TriggerSource trigger_source
        +str darja_transcript
        +JSON parsed_intent_json
        +JSON mcp_tools_invoked
        +JSON skills_executed
        +str final_recommendation
        +float confidence_score
        +datetime created_at
    }
    class TransferOrder {
        +int id ~PK~
        +int quantity
        +Status status
        +datetime created_at
    }
    class OnChainZKReceipt {
        +int id ~PK~
        +str zk_commitment_hash ~unique~
        +JSON public_inputs_json
        +str tx_hash ~unique~
        +int block_number
        +str network_name
        +bool is_verified_on_chain
    }

    class Role {
        <<TextChoices>>
        CLINIC_PHARMACIST
        REGIONAL_AUDITOR
        NATIONAL_ADMIN
        AGENT_SERVICE
    }
    class ClinicType {
        <<TextChoices>>
        CNAM_POLYCLINIC
        REGIONAL_HOSPITAL
        BASIC_HEALTH_CENTER
    }
    class TherapeuticClass {
        <<TextChoices>>
        DIABETES
        HYPERTENSION
        CARDIOLOGY
        ONCOLOGY
        RESPIRATORY
    }
    class Protocol {
        <<TextChoices>>
        gRPC
        REST
        GraphQL
    }
    class AnomalyType {
        <<TextChoices>>
        EPIDEMIC_SURGE
        HOARDING
        DUPLICATE_PRESCRIPTION
        STOCKOUT_RISK
    }
    class Severity {
        <<TextChoices>>
        LOW
        MEDIUM
        CRITICAL
    }
    class TriggerSource {
        <<TextChoices>>
        GRPC_ANOMALY
        DARJA_INTENT
        SCHEDULED_AUDIT
    }
    class Status {
        <<TextChoices>>
        PROPOSED
        APPROVED
        ANCHORED
        REJECTED
    }
    class Governorate {
        <<TextChoices>>
        Ariana .. Zaghouan_24
    }

    StakeholderUser ..> Role
    StakeholderUser ..> Governorate
    Clinic ..> ClinicType
    Clinic ..> Governorate
    Medication ..> TherapeuticClass
    Patient ..> TherapeuticClass
    Patient ..> Governorate
    DispensationEvent ..> Protocol
    AnomalyAndForecastEvent ..> AnomalyType
    AnomalyAndForecastEvent ..> Severity
    AgentLoopExecution ..> TriggerSource
    TransferOrder ..> Status

    StakeholderUser "0..*" --> "0..1" Clinic : clinic (SET_NULL)
    Clinic "1" *-- "0..*" MedicationStock : clinic - stocks (CASCADE)
    Medication "1" *-- "0..*" MedicationStock : medication - stocks (CASCADE)
    Clinic "1" <-- "0..*" Patient : registered_clinic (PROTECT)
    Patient "1" *-- "0..*" Prescription : prescriptions (CASCADE)
    Medication "1" <-- "0..*" Prescription : medication (PROTECT)
    Clinic "1" <-- "0..*" Prescription : prescriber_clinic (PROTECT)
    Clinic "1" *-- "0..*" DispensationEvent : dispensations (CASCADE)
    Medication "1" <-- "0..*" DispensationEvent : medication (PROTECT)
    Prescription "0..1" <-- "0..*" DispensationEvent : prescription (SET_NULL)
    Clinic "1" *-- "0..*" AnomalyAndForecastEvent : anomalies (CASCADE)
    Medication "1" <-- "0..*" AnomalyAndForecastEvent : medication (PROTECT)
    AnomalyAndForecastEvent "0..1" <-- "0..*" AgentLoopExecution : anomaly (SET_NULL)
    AgentLoopExecution "1" *-- "0..1" TransferOrder : agent_execution - transfer_order (CASCADE)
    AgentLoopExecution "1" *-- "0..1" OnChainZKReceipt : agent_execution - zk_receipt (CASCADE)
    Medication "1" <-- "0..*" TransferOrder : medication (PROTECT)
    Clinic "1" <-- "0..*" TransferOrder : from_clinic (PROTECT)
    Clinic "1" <-- "0..*" TransferOrder : to_clinic (PROTECT)
```

## Contraintes d'intégrité (base de données)

| Modèle | Contrainte / Index |
|---|---|
| `StakeholderUser` | `db_index(governorate)` |
| `Clinic` | `UUID` PK · `unique(code)` · `db_index(governorate)` |
| `Medication` | `unique(code)` · `db_index(therapeutic_class)` |
| `MedicationStock` | `unique(clinic, medication)` (`unique_stock_per_clinic_medication`) |
| `Patient` | `unique(cnam_id_hash)` · `db_index(governorate)` |
| `Prescription` | `valid_until >= issued_at` (`prescription_valid_after_issue`) · `daily_dose_units > 0` (`prescription_dose_positive`) · index `(patient, medication)` |
| `DispensationEvent` | `units_dispensed > 0` (`dispensation_units_positive`) · `db_index(timestamp)` · index `(clinic, medication, -timestamp)` |
| `AnomalyAndForecastEvent` | index `(severity, -detected_at)` |
| `AgentLoopExecution` | `db_index(thread_id)` |
| `TransferOrder` | `from_clinic != to_clinic` (`transfer_between_distinct_clinics`) · `quantity > 0` (`transfer_quantity_positive`) |
| `OnChainZKReceipt` | `unique(zk_commitment_hash)` · `unique(tx_hash)` |

## Énumérations (`TextChoices`)

- **Governorate** : les 24 gouvernorats tunisiens (`Ariana`, `Beja`, `Ben_Arous`, `Bizerte`, `Gabes`, `Gafsa`, `Jendouba`, `Kairouan`, `Kasserine`, `Kebili`, `Kef`, `Mahdia`, `Manouba`, `Medenine`, `Monastir`, `Nabeul`, `Sfax`, `Sidi_Bouzid`, `Siliana`, `Sousse`, `Tataouine`, `Tozeur`, `Tunis`, `Zaghouan`).
- **StakeholderUser.Role** : `CLINIC_PHARMACIST`, `REGIONAL_AUDITOR`, `NATIONAL_ADMIN`, `AGENT_SERVICE`.
- **Clinic.ClinicType** : `CNAM_POLYCLINIC`, `REGIONAL_HOSPITAL`, `BASIC_HEALTH_CENTER`.
- **TherapeuticClass** : `DIABETES`, `HYPERTENSION`, `CARDIOLOGY`, `ONCOLOGY`, `RESPIRATORY`.
- **DispensationEvent.Protocol** : `gRPC`, `REST`, `GraphQL`.
- **AnomalyAndForecastEvent.AnomalyType** : `EPIDEMIC_SURGE`, `HOARDING`, `DUPLICATE_PRESCRIPTION`, `STOCKOUT_RISK`.
- **AnomalyAndForecastEvent.Severity** : `LOW` (≤ 1,8σ), `MEDIUM` (1,8σ–3σ), `CRITICAL` (> 3σ ou runway < 5 j).
- **AgentLoopExecution.TriggerSource** : `GRPC_ANOMALY`, `DARJA_INTENT`, `SCHEDULED_AUDIT`.
- **TransferOrder.Status** : `PROPOSED`, `APPROVED`, `ANCHORED`, `REJECTED`.
