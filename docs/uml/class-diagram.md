# Diagramme de classes — Tunihara-MedGuard (Track 5)

Correspond exactement à `backend/tunisovereign_core/models.py` (migration `0001_initial`).
Rendu : GitHub affiche le diagramme ; dans VS Code, ouvrir l'aperçu Markdown (extension Mermaid) ; export PNG via <https://mermaid.live>.

```mermaid
classDiagram
    direction LR

    class StakeholderUser {
        <<AbstractUser>>
        +Role role
        +Governorate governorate
        +str wallet_address
        +str preferred_dialect
    }
    class Role {
        <<TextChoices>>
        CLINIC_PHARMACIST
        REGIONAL_AUDITOR
        NATIONAL_ADMIN
        AGENT_SERVICE
    }
    class Clinic {
        +UUID id
        +str code «unique»
        +str name
        +Governorate governorate «index»
        +ClinicType clinic_type
        +str contract_address
        +datetime created_at
    }
    class Medication {
        +str code «unique»
        +str dci_name
        +TherapeuticClass therapeutic_class «index»
        +str unit
        +bool is_cnam_reimbursed
    }
    class MedicationStock {
        +int quantity_on_hand
        +int daily_quota_limit
        +float avg_daily_dispensation_14d
        +datetime updated_at
        +runway_days() float
    }
    class Patient {
        +str cnam_id_hash «unique, SHA-256»
        +Governorate governorate «index»
        +TherapeuticClass chronic_condition
        +hash_cnam_id(raw)$ str
    }
    class Prescription {
        +float daily_dose_units
        +date issued_at
        +date valid_until
    }
    class DispensationEvent {
        +datetime timestamp «index»
        +int units_dispensed
        +int stock_after
        +Protocol ingestion_protocol
    }
    class AnomalyAndForecastEvent {
        +datetime detected_at
        +AnomalyType anomaly_type
        +Severity severity
        +float z_score
        +float isolation_forest_score
        +float stock_runway_days
        +float forecasted_deficit_24h
    }
    class AgentLoopExecution {
        +str thread_id «index»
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
        +int quantity
        +Status status
        +datetime created_at
    }
    class OnChainZKReceipt {
        +str zk_commitment_hash «unique»
        +JSON public_inputs_json
        +str tx_hash «unique»
        +int block_number
        +str network_name
        +bool is_verified_on_chain
    }

    StakeholderUser ..> Role
    StakeholderUser "0..*" --> "0..1" Clinic : clinic
    Clinic "1" *-- "0..*" MedicationStock : stocks
    Medication "1" *-- "0..*" MedicationStock : stocks
    Clinic "1" <-- "0..*" Patient : registered_clinic
    Patient "1" *-- "0..*" Prescription : prescriptions
    Medication "1" <-- "0..*" Prescription : medication
    Clinic "1" <-- "0..*" Prescription : prescriber_clinic
    Clinic "1" *-- "0..*" DispensationEvent : dispensations
    Medication "1" <-- "0..*" DispensationEvent : medication
    Prescription "0..1" <-- "0..*" DispensationEvent : prescription
    Clinic "1" *-- "0..*" AnomalyAndForecastEvent : anomalies
    Medication "1" <-- "0..*" AnomalyAndForecastEvent : medication
    AnomalyAndForecastEvent "0..1" <-- "0..*" AgentLoopExecution : anomaly
    AgentLoopExecution "1" *-- "0..1" TransferOrder : transfer_order
    AgentLoopExecution "1" *-- "0..1" OnChainZKReceipt : zk_receipt
    Medication "1" <-- "0..*" TransferOrder : medication
    Clinic "1" <-- "0..*" TransferOrder : from_clinic
    Clinic "1" <-- "0..*" TransferOrder : to_clinic
```

## Contraintes d'intégrité (base de données)

| Modèle | Contrainte |
|---|---|
| `MedicationStock` | `unique(clinic, medication)` |
| `Prescription` | `valid_until >= issued_at` · `daily_dose_units > 0` · index `(patient, medication)` |
| `DispensationEvent` | `units_dispensed > 0` · index `(clinic, medication, -timestamp)` |
| `AnomalyAndForecastEvent` | index `(severity, -detected_at)` |
| `TransferOrder` | `from_clinic != to_clinic` · `quantity > 0` |

## Énumérations (`TextChoices`)

- **Governorate** : les 24 gouvernorats tunisiens.
- **TherapeuticClass** : DIABETES, HYPERTENSION, CARDIOLOGY, ONCOLOGY, RESPIRATORY.
- **Clinic.ClinicType** : CNAM_POLYCLINIC, REGIONAL_HOSPITAL, BASIC_HEALTH_CENTER.
- **DispensationEvent.Protocol** : gRPC, REST, GraphQL.
- **AnomalyType** : EPIDEMIC_SURGE, HOARDING, DUPLICATE_PRESCRIPTION, STOCKOUT_RISK.
- **Severity** : LOW (≤ 1,8σ), MEDIUM (1,8σ–3σ), CRITICAL (> 3σ ou runway < 5 j).
- **TriggerSource** : GRPC_ANOMALY, DARJA_INTENT, SCHEDULED_AUDIT.
- **TransferOrder.Status** : PROPOSED, APPROVED, ANCHORED, REJECTED.
