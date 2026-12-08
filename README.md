# 🇹🇳 Tunihara-MedGuard — Track 5 (DS2 2026–2027)

> **Predictive CNAM Chronic-Care Medication Guard & Epidemiological Shortage Forecaster.**
> Plateforme Django 6 multi-protocole (REST, GraphQL, gRPC, SSE) qui détecte les pics de demande et les ruptures de médicaments chroniques CNAM, puis laisse un agent LangGraph organiser un transfert entre cliniques, prouvé sur une blockchain locale sans aucune donnée médicale.
>
> **Prototype universitaire** (ISG Tunis) : toutes les données sont fictives. Les alertes et transferts ne sont pas des avis médicaux.

**Équipe :** Yassine Hsairi (P1 : GraphQL, temps réel, dashboard) · Nedhir Souissi (P2 : UML, Solidity, Web3, n8n) · Lobna Habachi (P3 : gRPC, simulateur, ML, chaîne gRPC → agent) · Abderrahmen Ben Naya (P4 : serveur MCP, skills, agent LangGraph).

## ▶️ Lancer le projet

Prérequis : **Docker Desktop** démarré (« Engine running »). Toutes les commandes se lancent **dans ce dossier**.

1. Créer le fichier de configuration et remplacer chaque `change-me` par une valeur de votre choix :
   ```bash
   cp .env.example .env
   ```
   Clé Groq facultative : mettre `GROQ_API_KEY`, ou `LLM_PROVIDER=none` (l'agent applique alors ses règles déterministes).
2. Construire et lancer les **10 services** (la première fois : environ 10 à 15 minutes) :
   ```bash
   docker compose up -d --build
   ```
3. Charger les données de démo (12 cliniques, 8 médicaments, 96 stocks, 60 patients, 4 comptes) :
   ```bash
   docker compose exec web python manage.py seed_medguard
   ```
4. Déployer le contrat sur Anvil, **à refaire après chaque redémarrage d'Anvil** (la blockchain locale repart de zéro), puis redémarrer les services qui l'utilisent :
   ```bash
   docker compose exec web python -m contracts.deploy_anvil --write-env
   docker compose restart web grpc celery-worker
   ```
5. Lancer les tests (résultat attendu : **171 passed**) :
   ```bash
   docker compose exec web pytest -q
   ```
6. Démo de bout en bout : simulateur → gRPC → ML → agent → ancrage blockchain :
   ```bash
   docker compose exec grpc python -m simulator.realistic_simulator --from-db --clinics KAS-HR-01,GAF-HR-01 --days 25 --end-today --csv-out /tmp/t13.csv
   ```
   Attendu : des lignes « agent lancé, thread_id=… » ; l'agent **propose** chaque transfert (statut `PROPOSED`, exécution `AWAITING_APPROVAL`).
   Connecté en `admin_national`, ouvrir l'inspecteur de l'agent et cliquer **Approuver et ancrer** (ou **Refuser**) : le transfert passe `ANCHORED` et apparaît dans le panneau blockchain.
   Équivalent API : `POST /api/v1/transfer-orders/{id}/approve/` ou `/reject/` (réservé à l'admin national, 403 pour les autres rôles).
7. Recalculer les métriques ML (Precision, Recall, F1) :
   ```bash
   docker compose exec web python manage.py evaluate_detector --out /tmp/metrics
   ```

### Services et adresses

| Service | Adresse | Rôle |
|---|---|---|
| `web` | http://localhost:8000 | Django : admin `/admin/`, JWT `/api/auth/`, REST `/api/v1/`, GraphQL `/graphql/`, SSE `/events/` |
| `dashboard` | http://localhost:8501 | Centre de pilotage Streamlit |
| `grpc` | localhost:50051 | Ingestion des dispensations (proto3, HMAC) → ML → agent |
| `mcp` | http://localhost:8001/mcp | Serveur MCP `CNAMQuotaMCP` (3 resources, 3 tools, 1 prompt) |
| `anvil-blockchain` | http://localhost:8545 | Blockchain locale (chain ID 31337), contrat `MedGuardTransferLedger` |
| `n8n-boundary` | http://localhost:5678 | Alertes sortantes et audit planifié (workflows dans `workflows/`) |
| `celery-worker` / `celery-beat` | — | Tâches en arrière-plan (audit des stocks, ML) |
| `db` / `redis` | localhost:5433 / 6379 | PostgreSQL 16 / Redis 7 |

### Comptes de démo

Mot de passe commun : la valeur de `DEMO_USER_PASSWORD` dans `.env`.

| Compte | Rôle | Où l'utiliser |
|---|---|---|
| `admin_national` | Administrateur national | **Seul compte admis dans l'admin Django** ; dashboard ; API |
| `auditeur_sfax` | Auditeur CNAM régional | Dashboard (vue complète : alertes, agent, blockchain) ; API |
| `pharmacien_tunis` | Pharmacien (clinique TUN-CNAM-01) | Dashboard ; `POST /api/v1/darja-intent/` (demande en darja) |
| `agent_service` | Compte de service de l'agent | API (lecture des données d'audit) |

Collection Postman : `docs/postman/tunihara-medguard.postman_collection.json`.

## 🧭 Architecture

```
Simulateur ─gRPC+HMAC─► grpc ─► PostgreSQL ─► ML (z-score 14 j + IsolationForest)
                                                   │ anomalie CRITICAL
Pharmacien ─REST+JWT─► web (darja-intent) ─────────┤
                                                   ▼
                      Agent LangGraph (checkpoint PostgreSQL, Groq ou règles fixes)
            intake → mcp_context → ml_verification → plan_transfer → policy_gate ⇄ replan
                                              → zk_prover → smart_contract → finalize
                 │ client MCP (HTTP)                         │ Web3.py
                 ▼                                           ▼
          CNAMQuotaMCP (quotas, stocks, surplus)   MedGuardTransferLedger.sol (Anvil)
                                                             │ reçu (tx_hash)
          Dashboard Streamlit ◄─ SSE /events/ + GraphQL ─────┘──► webhook n8n
```

| Partie | Fichiers principaux |
|---|---|
| Modèles (11) et sécurité JWT / rôles | `backend/tunisovereign_core/models.py`, `security.py` |
| REST, GraphQL, temps réel | `api_rest.py`, `schema_graphql.py`, `graphql_view.py`, `events.py`, `config/asgi.py` |
| gRPC et simulateur | `protos/tunihara.proto`, `grpc_service/`, `simulator/` |
| ML et évaluation | `backend/tunisovereign_core/ml/`, `ml_anomaly.py`, `docs/metrics/ml_report.md` |
| Serveur MCP | `mcp_server/cnam_quota_mcp.py` |
| Agent et skills | `agent/graph.py`, `agent/skills/medguard_skills.py`, `agent/llm.py`, `agent/mcp_client.py` |
| Blockchain | `contracts/MedGuardTransferLedger.sol`, `contracts/ledger_client.py`, `contracts/deploy_anvil.py` |
| n8n et Celery | `backend/tunisovereign_core/n8n_boundary.py`, `tasks.py`, `ml_tasks.py`, `workflows/` |
| Dashboard | `dashboard/streamlit_command_center.py` |
| UML | `docs/uml/class-diagram.md` (+ `.png`), `docs/uml/sequence-diagram.md` (+ `.png`) |

## 📊 Résultats vérifiés

- **169 tests pytest** verts, dont 4 tests d'intégration blockchain sur Anvil ; **4 tests Forge** du contrat.
- **Métriques ML** (`docs/metrics/ml_report.md`, scénario de 120 jours, graine 42) :

| Détecteur | Precision | Recall | F1 |
|---|---|---|---|
| Z-score seul (z > 3σ) | 0,73 | 0,69 | 0,71 |
| IsolationForest | 0,54 | 0,76 | 0,63 |
| **Détecteur complet** | **0,75** | **0,99** | **0,85** |

- **Démo complète** : des anomalies détectées par le ML déclenchent l'agent, qui plafonne la quantité au quota CNAM (boucle `replan`) puis s'arrête (`interrupt` LangGraph, état gardé dans le checkpoint PostgreSQL) jusqu'à la décision de l'admin national ; après approbation il reprend et ancre l'engagement sur Anvil (transaction confirmée, `status 1`).

## ⚠️ Limites connues

- Un seul niveau d'approbation (admin national) ; pas de double validation ni de délai d'expiration des propositions.
- L'« engagement ZK » est un engagement SHA-256 salé, pas une preuve à divulgation nulle (zk-SNARK) ; aucune donnée médicale ne part on-chain.
- Demande darja en texte seulement (pas de reconnaissance vocale Whisper).
- `POST /api/v1/darja-intent/` exécute l'agent dans la requête (quelques secondes) et renvoie une erreur 500 si la blockchain est injoignable.
- Anvil est une blockchain de test locale : le contrat doit être redéployé après chaque redémarrage (étape 4).
- Les fichiers `agent/langgraph_agent.py`, `agent/skills/tunisovereign_skills.py`, `mcp_server/tunisovereign_mcp.py` et `contracts/web3_zk_client.py` viennent du template d'origine et ne sont plus utilisés.

### Écarts corrigés par rapport au template

- `Dockerfile` en Python 3.11 alors que Django 6 exige ≥ 3.12 → Python 3.13.
- `requirements.txt` sans versions (`mcp>=1.1.0` installait la 2.x, où `mcp.server.fastmcp` n'existe plus) → versions verrouillées (`mcp` 1.30.0).
- Aucun projet Django (`manage.py`, `settings`, `urls`) → créé ; secrets lus depuis `.env`.
- Agent sans LangGraph, `tx_hash` fabriqué, GraphQL en dur, serveur gRPC non enregistré → remplacés par des implémentations réelles et testées.

---

# Annexe : README d'origine du template (référence, non mis à jour)

# 🇹🇳 TuniSovereign-AI: Multi-Protocol Django 6, Agentic Swarms, MCP & Zero-Knowledge Blockchain Starter Template

> **Official DS2 Capstone Starter Template (Academic Year 2026–2027)**  
> **Course:** *AI Engineering and Software Architecture in the Era of AI and AI Agents*  
> **Target Audience:** 3rd Year Licence in Business Intelligence (`3-BI`) & Business Information Systems (`3-BIS`)  
> **Institution:** Higher Institute of Management of Tunis (**ISG Tunis**) — University of Tunis  
> **Prepared by:** Chaouki Bayoudhi  
> **Core Stack:** Python 3.11+ · Django 6 · DRF · Strawberry GraphQL · gRPC (`proto3`) · IsolationForest · FastMCP · LangGraph · Solidity (`Foundry Anvil`) · Web3.py · n8n · Streamlit

## 📅 Key Academic Dates (DS2 2026–2027)

| Milestone | Date & Time | Details |
| :--- | :--- | :--- |
| **Project Kickoff** | **Tuesday, November 10, 2026** | Start of the 4-Week Engineering Schedule |
| **Final Submission Deadline** | **Tuesday, December 8, 2026 at 23:59 (Tunis Time)** | Submit single `.zip` or `.rar` archive to `homework.isg@gmail.com` |
| **In-Class Oral Defenses** | **Wednesday, Dec 9 – Friday, Dec 11, 2026** | Live code walkthrough, parameter modification & individual Q&A |

## 🏗️ System Architecture Overview

**TuniSovereign-AI** is a 6-layer service-oriented and agentic reference architecture designed for Tunisian public-interest infrastructure across interior and coastal governorates (*Kasserine, Sidi Bouzid, Gafsa, Kairouan, Tozeur, Sfax, Béja*).

```text
+---------------------------------------------------------------------------------------------------+
|                   LAYER 6: PROGRAMMATIC COMMAND CENTER & BOUNDARY AUTOMATION                      |
|     Streamlit + Plotly Geospatial Cockpit (Port 8501)  |  n8n Boundary Webhook Workflows (5678)   |
+-------------------------------------------+-------------------------------------------------------+
                                            |
                    REST (JSON) / Strawberry GraphQL (/graphql/) / WebSockets
                                            v
+---------------------------------------------------------------------------------------------------+
|                 LAYER 1: MULTI-PROTOCOL DJANGO 6 CORE & CUSTOM JWT RBAC GATEWAY                   |
|  - StakeholderUser (4 Roles: COOP_MEMBER, REGIONAL_AUDITOR, NATIONAL_ADMIN, AGENT_SERVICE)        |
|  - DRF ViewSets + Custom SimpleJWT Claims (role, governorate, wallet_address)                     |
|  - Strawberry GraphQL Schema + DataLoader Batching (Zero N+1 SQL Queries)                         |
|  - gRPC Binary Servicer (proto3 on Port 50051) <--- Tunisian Diurnal Sensor Simulator (HMAC-SHA)  |
+-------------------+-----------------------------------+-------------------------------------------+
                    |                                   |
                    v                                   v
+---------------------------------------+   +-------------------------------------------------------+
| LAYER 2: DUAL ML ANOMALY & FORECAST   |   | LAYER 3 & 4: STATEFUL LANGGRAPH AGENT + FASTMCP       |
| - IsolationForest + Rolling Z-Score   |   | - Cyclic StateGraph (Intake -> Anomaly -> MCP Tool    |
| - Diurnal Semi-Arid / Cold-Chain Sim  |   |   -> Policy Self-Correction Gate -> ZK Prover)        |
| - Precision / Recall / F1 Harness     |   | - FastMCP Server (@mcp.resource & @mcp.tool)          |
+---------------------------------------+   | - 3 Modular Skills (Darja NLP, Anomaly, ZK Web3)      |
                                            +---------------------------+---------------------------+
                                                                        |
                                                       Web3.py + Salted SHA-256 Witness
                                                                        v
+---------------------------------------------------------------------------------------------------+
|              LAYER 5: ZERO-KNOWLEDGE PRIVACY COMMITMENTS & SOLIDITY SMART CONTRACT                |
|  TuniSovereignLedger.sol on Local Foundry Anvil (Port 8545, ChainID 31337) or Polygon Amoy        |
|  Verifies: approved_units <= max_quota on-chain without exposing private citizen/plot coordinates |
+---------------------------------------------------------------------------------------------------+
```

## 📂 Repository Structure

```text
tunisovereign_ds2_starter_template/
├── backend/
│   └── tunisovereign_core/
│       ├── models.py                      # 7 core Django 6 ORM models & custom StakeholderUser
│       ├── api_rest.py                    # DRF ViewSets, custom SimpleJWT claims & Darja webhook
│       ├── schema_graphql.py              # Strawberry GraphQL schema with DataLoader batching
│       └── ml_anomaly.py                  # IsolationForest + Rolling Z-Score & Precision/Recall/F1 harness
├── protos/
│   └── tunisovereign.proto                # Contract-first Protocol Buffers (proto3) specification
├── grpc_service/
│   └── server.py                          # Binary gRPC server (StreamTelemetry & TriggerUrgentAudit)
├── simulator/
│   └── tunisian_simulator.py              # Multi-governorate diurnal telemetry & anomaly stream generator
├── mcp_server/
│   └── tunisovereign_mcp.py               # Official Python FastMCP server (@mcp.resource & @mcp.tool)
├── agent/
│   ├── langgraph_agent.py                 # 5-node stateful LangGraph StateGraph orchestration loop
│   └── skills/
│       └── tunisovereign_skills.py        # 3 modular skills: DarjaDialectParser, TelemetryAnomaly, ZKSettlement
├── contracts/
│   ├── TuniSovereignLedger.sol            # Solidity ^0.8.20 smart contract enforcing quota compliance
│   └── web3_zk_client.py                  # Web3.py client & salted zero-knowledge commitment prover
├── workflows/
│   └── tunisovereign_n8n_boundary_workflow.json  # Ready-to-import n8n webhook & alert workflow
├── dashboard/
│   └── streamlit_command_center.py        # Interactive Streamlit + Plotly Command-Center Dashboard
├── docker-compose.yml                     # Full containerized stack (Postgres 16, Redis 7, Anvil, n8n, UI)
├── Dockerfile                             # Python 3.11 container image definition
├── requirements.txt                       # Python dependencies anchored on Django >= 6.0
├── .env.example                           # Environment template for Django, Postgres, Groq/Ollama & Web3
└── LICENSE                                # MIT License
```

## 🚀 Quickstart Guide

### Option A: Containerized Stack with Docker Compose

1. **Copy the environment template:**
   ```bash
   cp .env.example .env
   ```

2. **Build and launch all services (PostgreSQL 16, Redis 7, Foundry Anvil EVM, n8n, and Streamlit Cockpit):**
   ```bash
   docker compose up --build
   ```

3. **Access running endpoints:**
   - **Streamlit Command Center:** `http://localhost:8501`
   - **Foundry Anvil Local EVM RPC:** `http://localhost:8545` (`ChainID: 31337`)
   - **n8n Boundary Workflow Editor:** `http://localhost:5678`

### Option B: Local Python Virtual Environment (Step-by-Step Verification)

1. **Create and activate a virtual environment:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Compile the Protocol Buffers (`proto3`) schema into Python gRPC stubs:**
   ```bash
   python -m grpc_tools.protoc \
     -I./protos \
     --python_out=./grpc_service \
     --grpc_python_out=./grpc_service \
     ./protos/tunisovereign.proto
   ```

3. **Run the Tunisian Governorate Telemetry Simulator:**
   ```bash
   python simulator/tunisian_simulator.py
   ```

4. **Run the `IsolationForest` ML Anomaly Benchmark (`Precision`, `Recall`, `F1-Score`):**
   ```bash
   python backend/tunisovereign_core/ml_anomaly.py
   ```
   *Sample Output:*
   ```text
   ML Anomaly Evaluation Metrics: {'samples': 500, 'injected_anomalies': 40, 'detected_anomalies': 40, 'precision': 0.875, 'recall': 0.875, 'f1_score': 0.875}
   ```

5. **Execute the End-to-End Stateful `LangGraph` Agent + `FastMCP` + ZK Blockchain Settlement Loop:**
   ```bash
   python agent/langgraph_agent.py
   ```
   *Sample Output:*
   ```text
   [TuniSovereign-AI Agent | Thread ds2-kasserine-2026-001] Parsed Darja request for Kasserine (Node KAS-SBEITLA-PLOT-04). Anomaly status: CRITICAL (confidence=0.841). MCP approved 3200.0 units (<= 4200.0 max quota). Anchored ZK Commitment 0x7b98ec43b497351b... in Tx 0x3f8a901c2d4e6f8a...
   ```

6. **Launch the Interactive Command-Center Cockpit:**
   ```bash
   streamlit run dashboard/streamlit_command_center.py
   ```

## 🌍 The 8 Tunisian National Impact Tracks

Every student group (4 students) implements the unified 6-layer **Django 6** architecture applied to **Track 01 (Default Flagship)** or one of the 8 Tunisian National Impact Tracks:

| Track | Code Name | Tunisian Socio-Economic Domain & Core Mission |
| :---: | :--- | :--- |
| **Track 01** | **TunicChain-Sovereign** *(Flagship)* | Autonomous ZK Water, SONEDE/GDA Aquifer & Agricultural Cooperative Network for Interior Governorates |
| **Track 02** | **PharmaSovereign-TN** | Autonomous ZK Drug Authenticity, PCT Cold-Chain Telemetry & Anti-Shortage Protocol |
| **Track 03** | **TuniRemit-DAO** | Autonomous Diaspora Remittance-to-Capital Swarm & Regional Micro-Syndicate Engine |
| **Track 04** | **Baladiya-Trust** | Participatory Municipal Budgeting, Quadratic Funding & Geo-Verified Public Works Engine |
| **Track 05** | **Tunihara-MedGuard** | Predictive CNAM Subsidized Chronic-Care Medication Guard & Epidemiological Forecaster |
| **Track 06** | **TuniSkill-DID** | Autonomous University-to-Industry Skills-Mismatch Auditor & W3C Verifiable Credential Marketplace |
| **Track 07** | **SolarSouk-STEG** | Autonomous Agrivoltaic & Rooftop Solar Micro-Grid Balancing & ZK Carbon-Credit Cooperative |
| **Track 08** | **SoukElFallah-FairTrade** | Autonomous Olive-Oil, Dates & Cereal Anti-Speculation, Price-Stabilization & Export Traceability |

## 🗓️ Structured 4-Week Engineering Roadmap (Nov 10 – Dec 8, 2026)

- **Week 1 (Nov 10 – Nov 17, 2026) — Multi-Protocol Django 6 Foundation (`REST + GraphQL + gRPC + Auth`):**
  Initialize PostgreSQL/Redis in `docker-compose.yml`, custom `StakeholderUser` (4 roles), UML Class & Sequence Diagrams, custom `SimpleJWT` endpoints, DRF ViewSets, Strawberry GraphQL with `DataLoader`, and `grpcio` telemetry ingestion.
- **Week 2 (Nov 18 – Nov 24, 2026) — ML Anomaly Engine, Custom `FastMCP` Server & Modular Skills:**
  Implement `IsolationForest` + Rolling Statistical Z-Score anomaly detection with Precision/Recall/F1 evaluation, expose domain `@mcp.resource()` and `@mcp.tool()` endpoints via `FastMCP`, and unit-test the 3 modular Agent Skills.
- **Week 3 (Nov 25 – Dec 1, 2026) — Cyclic `LangGraph` Agent & ZK Solidity Settlement:**
  Wire the 5-node `LangGraph` state machine with policy self-correction loops, compile and deploy `TuniSovereignLedger.sol` on local Foundry Anvil, and anchor salted SHA-256 / ZK range commitments via `Web3.py`.
- **Week 4 (Dec 2 – Dec 8, 2026) — Command-Center Dashboard, `n8n` Boundary Automation & Packaging:**
  Connect the live Governorate Map, Telemetry Charts, Agent Trace Console, and On-Chain Verifier in Streamlit/Web UI, import `workflows/tunisovereign_n8n_boundary_workflow.json`, record the 5–10 min `.mp4` demo video, and submit by **Tuesday, December 8, 2026 at 23:59**.

## 📊 20-Point Evaluation Rubric Summary

| Section | Architectural Component | Points |
| :--- | :--- | :---: |
| **1** | **UML Modeling & Architectural Justification** (Class Diagram, Sequence Diagram, Protocol & Agent Comparison Matrices) | **2.50** |
| **2** | **Django 6 Core, Custom JWT RBAC & Multi-Protocol API Layer** (DRF REST + Strawberry GraphQL `DataLoader` + `gRPC` `proto3`) | **4.00** |
| **3** | **ML Anomaly Detection & Forecasting Engine** (`IsolationForest` + Z-Score/Forecasting + Precision/Recall/F1 Benchmark) | **2.50** |
| **4** | **Stateful `LangGraph` Loop, Custom `FastMCP` Server & 3 Modular Agent Skills** | **3.00** |
| **5** | **Blockchain Smart Contract (`TuniSovereignLedger.sol`) & Zero-Knowledge Privacy Layer** | **1.50** |
| **6** | **Programmatic Dashboard, Real-Time Streaming, `n8n` Boundary Automation & Docker Reproducibility** | **1.50** |
| **7** | **Individual Oral Defense, Live Code Walkthrough & Q&A Mastery** | **5.00** |
| **Total** | **DS2 Capstone Total Score** | **20.00** |

## 📬 Submission Instructions

Send a single compressed archive (`.zip` or `.rar`) to **`homework.isg@gmail.com`** before **Tuesday, December 8, 2026 at 23:59 (Tunis Time)** with the subject line:
```text
[DS2 2026-2027 - Track #X] Track Name - [Section: BI1/BI2/BIS1/BIS2] - [Group Number & Members]
```
Your archive must include:
1. Complete executable source code, `docker-compose.yml`, and `README.md`.
2. Presentation slides (`.pptx` and `.pdf`) containing your UML diagrams, architecture diagrams, comparison matrices, screenshots, and F1 evaluation metrics.
3. A 5–10 minute end-to-end demonstration video (`.mp4`).

**Author & Coordinator:** Chaouki Bayoudhi — Higher Institute of Management of Tunis (ISG Tunis), University of Tunis.
