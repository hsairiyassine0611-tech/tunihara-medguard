# Diagramme de séquence — pic de dispensation → transfert inter-cliniques ancré on-chain

Scénario cible du Track 5 (Table 2 : alerte si > 3σ sur la moyenne mobile 14 jours ou stock runway < 5 jours).
Export PNG généré dans `docs/uml/sequence-diagram.png`.

```mermaid
sequenceDiagram
    autonumber
    participant SIM as Simulateur cliniques
    participant GRPC as MedGuardService (gRPC proto3)
    participant DJ as Django 6 (ORM + signaux)
    participant ML as Détecteur ML (Z-score 14 j + IsolationForest)
    participant AG as Agent LangGraph (PostgresSaver)
    participant MCP as CNAMQuotaMCP (FastMCP)
    participant ZK as ZKPatientEligibilityProverSkill
    participant WEB3 as ledger_client.py (Web3.py)
    participant SC as MedGuardTransferLedger.sol (Anvil)
    participant DASH as Dashboard Streamlit (SSE + GraphQL)
    participant N8N as n8n Boundary

    SIM->>GRPC: StreamDispensation(stream DispensationPacket + HMAC)
    GRPC->>DJ: vérifie HMAC, crée DispensationEvent + décrémente MedicationStock
    DJ->>ML: évalue (clinique, médicament) sur fenêtre 14 j
    ML-->>DJ: AnomalyAndForecastEvent (z = 3,4σ, runway = 2,0 j) CRITICAL
    DJ--)DASH: post_save -> Redis -> SSE /events/ {"type": "anomaly"}
    DJ--)N8N: webhook sortant CRITICAL (sans donnée médicale)
    GRPC-->>SIM: IngestAck(accepted_count, rejected_count, anomaly_triggered, agent_thread_id)

    DJ->>AG: run_agent("GRPC_ANOMALY", anomaly_id)
    AG->>MCP: resource cnam://clinic/{code}/stock + cnam://governorate/{gov}/quota-policy
    AG->>MCP: tool find_inter_clinic_surplus + compute_transfer_allocation
    MCP-->>AG: clinique donneuse + recommended_units + max_quota_units (7 x quota/j)
    AG->>MCP: tool check_cnam_quota(units, max_quota)
    alt quota dépassé (within_quota == false)
        MCP-->>AG: within_quota = false
        AG->>AG: replan : plafonner units = max_quota (boucle cyclique)
        AG->>MCP: tool check_cnam_quota(units, max_quota)
        MCP-->>AG: within_quota = true
    else quota respecté
        MCP-->>AG: within_quota = true
    end

    AG->>ZK: execute(eligible_patient_hashes, medication_code, units, max_quota)
    ZK-->>AG: engagement salé C = SHA-256(...) + sel CSPRNG gardé hors chaîne
    AG->>DJ: crée TransferOrder (PROPOSED)
    AG->>WEB3: anchor_transfer(order, C, public_inputs)
    WEB3->>SC: tx signée anchorTransfer(C, gouvernorat, thread_id, qté, max_quota)
    SC-->>WEB3: require(qté <= max_quota & non dupliqué) -> TransferAnchored (tx_hash, block_number)
    WEB3->>DJ: crée OnChainZKReceipt (is_verified_on_chain=True) + TransferOrder ANCHORED
    AG->>DJ: sauvegarde AgentLoopExecution (trace MCP, skills, recommandation)
    DJ--)DASH: post_save -> SSE /events/ {"type": "receipt" / "agent"} -> lecture /graphql/
    DJ--)N8N: webhook sortant reçu vérifié (tx_hash, gouvernorat, bloc)
    N8N-->>N8N: notification Telegram (si identifiants activés)
```

Aucune donnée médicale (ni identité CNAM, ni diagnostic, ni code médicament en clair, ni sel) ne part on-chain ni vers n8n : seuls l'engagement cryptographique `C` (`bytes32`), le gouvernorat, le `thread_id` et les quantités publiques (`quantity`, `maxQuota`) sont ancrés sur `MedGuardTransferLedger.sol`.
