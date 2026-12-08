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
5. Lancer les tests (résultat attendu : **172 passed**) :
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
- `POST /api/v1/darja-intent/` exécute l'agent dans la requête (quelques secondes) et renvoie une erreur 503 si un service (MCP, base) est injoignable.
- Anvil est une blockchain de test locale : le contrat doit être redéployé après chaque redémarrage (étape 4).

### Écarts corrigés par rapport au template

- `Dockerfile` en Python 3.11 alors que Django 6 exige ≥ 3.12 → Python 3.13.
- `requirements.txt` sans versions (`mcp>=1.1.0` installait la 2.x, où `mcp.server.fastmcp` n'existe plus) → versions verrouillées (`mcp` 1.30.0).
- Aucun projet Django (`manage.py`, `settings`, `urls`) → créé ; secrets lus depuis `.env`.
- Agent sans LangGraph, `tx_hash` fabriqué, GraphQL en dur, serveur gRPC non enregistré → remplacés par des implémentations réelles et testées ; le code de démonstration agricole du template a été retiré.

