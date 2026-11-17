# Diagramme de séquence — pic de dispensation → transfert inter-cliniques ancré on-chain

Scénario cible du Track 5 (Table 2 : alerte si > 3σ sur la moyenne mobile 14 jours ou stock runway < 5 jours).
Semaine 1 : flux REST/JWT et modèles en place ; gRPC (G4), ML (Week 2), agent, MCP et blockchain (Week 3) suivent ce diagramme.

```mermaid
sequenceDiagram
    autonumber
    participant SIM as Simulateur cliniques
    participant GRPC as Serveur gRPC (proto3)
    participant DJ as Django (ORM + signaux)
    participant ML as Détecteur ML (Z-score 14 j + IsolationForest)
    participant AG as Agent LangGraph
    participant MCP as CNAMQuotaMCP
    participant ZK as ZKPatientEligibilityProverSkill
    participant SC as MedGuardLedger.sol (Anvil)
    participant N8N as n8n

    SIM->>GRPC: StreamDispensation(stream DispensationPacket + HMAC)
    GRPC->>DJ: vérifie HMAC, enregistre DispensationEvent
    DJ->>ML: post_save → évalue (clinique, médicament)
    ML-->>DJ: AnomalyAndForecastEvent (z = 3,4σ, runway = 3,2 j) CRITICAL
    GRPC-->>SIM: IngestAck(accepted_count, anomaly_triggered, agent_thread_id)
    DJ->>AG: déclenche l'agent (thread_id, anomalie)
    AG->>MCP: resource cnam://governorate/{gov}/quota-policy
    AG->>MCP: tool find_inter_clinic_surplus(médicament, gouvernorat, besoin)
    MCP-->>AG: clinique source + quantité disponible
    AG->>MCP: tool check_cnam_quota(quantité, quota)
    alt quota dépassé
        MCP-->>AG: within_quota = false
        AG->>AG: re-planifier : plafonner la quantité (boucle)
    else quota respecté
        MCP-->>AG: within_quota = true
    end
    AG->>DJ: TransferOrder (PROPOSED)
    AG->>ZK: engagement C = H(hash_CNAM ∥ médicament ∥ qté ∥ quota ∥ sel)
    ZK->>SC: anchorTransfer(C, gouvernorat, thread_id, qté, quota)
    SC-->>ZK: tx_hash, block_number (require qté ≤ quota)
    ZK-->>DJ: OnChainZKReceipt + TransferOrder ANCHORED + AgentLoopExecution
    DJ->>N8N: webhook sortant (alerte + tx_hash)
    N8N-->>N8N: notifie la clinique et l'auditeur régional
```

Aucune donnée médicale ne part on-chain : seuls l'engagement `C`, le gouvernorat, le `thread_id` et les quantités publiques sont ancrés.
