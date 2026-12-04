# Reste à faire — Tunihara-MedGuard

> État au 25 novembre 2026. Aucun des travaux ci-dessous n'est commencé dans le dépôt. Cochez une case seulement quand le critère « Terminé quand » est **vérifié**.
> Répartition, contrats et calendrier : `PLAN.md`. Chaque travail a son dossier de notes dans `travail/personne-N-.../Txx-.../`.

## 0. Bloquant pour tous (à faire ce soir)

- [ ] **B0 — Publier le dépôt sur GitHub en privé** (P1). Étapes exactes en fin de document.
- [ ] Inviter P2, P3 et P4 comme collaborateurs ; chacun clone, crée son `.env` à partir de `.env.example` et lance `docker compose up`.
- [ ] Relire ensemble les contrats de `PLAN.md` § 3 (30 min).

---

## P1 — Yassine Hsairi

### T01 — GraphQL strawberry-django + DataLoader (7 h)
**But :** remplacer le schéma du template (données en dur) par une vraie API `/graphql/` (critère 1.2, 1,25 pt).
- [ ] Types strawberry-django pour Clinic, MedicationStock, AnomalyAndForecastEvent, AgentLoopExecution, OnChainZKReceipt.
- [ ] Requête imbriquée : gouvernorat → cliniques → stocks → anomalies → exécutions → reçus.
- [ ] DataLoader (ou l'optimiseur de strawberry-django) pour éviter le N+1.
- [ ] Authentification JWT sur `/graphql/` ; route dans `config/urls.py`.
- [ ] Test qui compte les requêtes SQL (`django_assert_max_num_queries`).

**Terminé quand :** la requête imbriquée répond, et son nombre de requêtes SQL ne grandit pas avec le nombre de cliniques (le test passe ; capture pour les slides).

### T02 — SSE (Channels) + worker Celery (6 h)
**But :** pousser en temps réel les anomalies, les exécutions de l'agent et les reçus vers le dashboard (critère 6.1).
- [ ] `ProtocolTypeRouter` dans `config/asgi.py` ; endpoint `/events/` (SSE), conforme au contrat de `PLAN.md`.
- [ ] Signal `post_save` sur AnomalyAndForecastEvent, AgentLoopExecution et OnChainZKReceipt → publication sur le channel layer Redis.
- [ ] Services `celery-worker` (et `celery-beat` pour l'audit planifié) dans `docker-compose.yml`.

**Terminé quand :** `curl -N localhost:8000/events/` affiche un événement dès qu'une anomalie est créée dans l'admin.

### T03 — Dashboard Streamlit (10 h)
**But :** ce que le jury voit (critère 6.1).
- [ ] Carte des gouvernorats (Folium) colorée selon les stocks critiques.
- [ ] Séries de dispensations et anomalies (Plotly).
- [ ] Inspecteur des exécutions de l'agent : nœuds traversés, outils MCP, skills, recommandation.
- [ ] Vérificateur de reçus : relit la transaction sur Anvil à partir du `tx_hash`.
- [ ] Connexion JWT avec un utilisateur de démo ; données lues via REST ou GraphQL.

**Terminé quand :** les 4 panneaux se mettent à jour pendant que le simulateur tourne.

### T04 — Docker Compose final + README (5 h)
- [ ] Tous les services démarrent avec `docker compose up --build` : web, grpc, mcp, celery, anvil, n8n, dashboard.
- [ ] README : architecture, lancement, comptes de démo, choix techniques, différences avec le template.

**Terminé quand :** un PC qui n'a **jamais** vu le projet le démarre en suivant uniquement le README.

### T05 — Métriques et captures (3 h)
- [ ] Tableau P/R/F1 (issu de T15), capture GraphQL avec le nombre de requêtes SQL, captures du dashboard, de Postman (200 et 403) et d'une transaction Anvil.

**Terminé quand :** les images sont dans `docs/captures/` et transmises à P2 pour les slides.

---

## P2 — Nedhir Souissi

### T06 — Relecture et appropriation des UML (2 h)
- [ ] Relire `docs/uml/` contre `models.py` ; corriger tout écart.
- [ ] Vérifier le rendu (VS Code Ctrl+Shift+V ou mermaid.live) ; exporter en PNG dans `docs/uml/`.

**Terminé quand :** les PNG existent, et P2 explique chaque relation sans notes.

### T07 — Contrat Solidity + tests Forge + déploiement (6 h)
- [ ] `contracts/MedGuardTransferLedger.sol` (adapté de `TuniSovereignLedger.sol`) : `require(qty <= maxQuota)`, refus du double ancrage, événement `TransferAnchored`.
- [ ] Tests Forge : ancrage valide, dépassement de quota rejeté, double ancrage rejeté.
- [ ] Script de déploiement sur Anvil ; adresse écrite dans `.env` (`CONTRACT_ADDRESS`).

**Terminé quand :** `forge test` est vert et le contrat est déployé sur le conteneur Anvil.

### T08 — Client Web3 réel + engagement ZK (5 h, difficile)
**But :** remplacer le `tx_hash` **fabriqué** du template par une vraie transaction (critères 5.1 et 5.2).
- [ ] `contracts/ledger_client.py` : `anchor_transfer(order, commitment, public_inputs) -> OnChainZKReceipt`, conforme au contrat. L'engagement `0x…` (32 octets) arrive déjà calculé par la skill ZK de P4 : il suffit de l'ancrer (`bytes32`) avec `units` et `max_quota`.
- [x] Engagement `C = SHA-256(racine des hash CNAM ∥ médicament ∥ qté ∥ quota ∥ sel)` avec sel aléatoire : **fait par P4** dans `agent/skills/medguard_skills.py` (`ZKPatientEligibilityProverSkill`, avec `verify()`).
- [ ] Envoi signé avec `AGENT_PRIVATE_KEY` (clé de test Anvil), attente du reçu, enregistrement de `OnChainZKReceipt` (bloc, `tx_hash`, `is_verified_on_chain=True`).
- [ ] Tests : aucune donnée médicale dans les entrées publiques ; quota dépassé = erreur.

**Terminé quand :** `cast receipt <tx_hash>` affiche la transaction, et l'événement relu contient l'engagement.

### T09 — Workflows n8n (5 h)
- [ ] Workflow sortant : webhook appelé par Django sur CRITICAL ou sur un reçu ancré → message Telegram ou e-mail.
- [ ] Workflow entrant : cron → POST vers Django (`N8N_INBOUND_TOKEN`).
- [ ] Export JSON dans `workflows/`.

**Terminé quand :** une anomalie CRITICAL déclenche une alerte reçue sur un téléphone.

### T10 — Slides (6 h)
- [ ] UML, architecture, matrice REST/GraphQL/gRPC, n8n contre cœur, différences avec le template, tableau des métriques, captures.
- [ ] Export en .pptx **et** en .pdf.

**Terminé quand :** les deux fichiers sont dans `docs/livrables/` et relus par un autre membre.

### T11 — Vidéo (5 h)
- [ ] Script : gRPC → anomalie → agent avec MCP et skills → tx on-chain → dashboard → alerte n8n.
- [ ] Tournage de 5 à 10 min en .mp4, après le gel du 5/12.

**Terminé quand :** la vidéo couvre les 5 éléments exigés par le PDF (§ 7.1).

---

## P3 — Lobna Habachi

### T12 — gRPC Track 5 (8 h)
**But :** fin de la Week 1 (critère 1.3, 1,25 pt). Le servicer du template n'est jamais enregistré et n'écrit rien en base.
- [ ] `.proto` : `DispensationPacket` (clinic_code, governorate, medication_code, therapeutic_class, units, stock_level, iso_timestamp, signature_hmac), `StreamDispensation` (client-streaming), `EvaluateClinicShortage` (unary).
- [ ] Stubs générés ; servicer enregistré (`add_..._to_server`) qui renvoie de vrais messages protobuf.
- [ ] Vérification du HMAC (`TELEMETRY_HMAC_SECRET`) ; écriture de `DispensationEvent` (protocole gRPC) et mise à jour du stock.
- [ ] Service `grpc` dans `docker-compose.yml` (port 50051) ; simulateur minimal.

**Terminé quand :** 1 000 paquets envoyés donnent 1 000 lignes en base ; un paquet avec un HMAC faux est rejeté.

### T13 — Simulateur réaliste (6 h)
- [ ] Rythmes jour/semaine (vendredi, ramadan, saison grippale) par clinique et par médicament.
- [ ] Injection **étiquetée** de pics épidémiques, d'accaparement, de doubles prescriptions et de ruptures ; graine fixe.
- [ ] Fichier d'étiquettes (CSV) pour l'évaluation.

**Terminé quand :** la même graine produit les mêmes données et les mêmes étiquettes.

### T14 — Détecteur ML (8 h, difficile)
- [ ] `evaluate_dispensation(event)`, conforme au contrat : Z-score sur la moyenne mobile de 14 jours (≤ 1,8σ LOW, de 1,8 à 3σ MEDIUM, > 3σ CRITICAL), runway < 5 j → CRITICAL, score IsolationForest.
- [ ] Mise à jour de `avg_daily_dispensation_14d` ; création de `AnomalyAndForecastEvent`.
- [ ] Déclenchement par signal ou tâche Celery.

**Terminé quand :** un pic injecté crée un événement CRITICAL avec son z-score ; des tests couvrent les 3 seuils.

### T15 — Banc d'évaluation P/R/F1 (4 h)
- [ ] Precision, Recall et F1 par type d'anomalie ; comparaison Z-score contre IsolationForest ; matrice de confusion.

**Terminé quand :** une seule commande génère le rapport (tableau + image) dans `docs/metrics/`.

### T16 — Chaîne gRPC → ML → agent (5 h)
- [ ] Sur une anomalie CRITICAL, appel de `run_agent("GRPC_ANOMALY", anomaly_id=...)` (bouchon tant que T19 n'est pas fini).
- [ ] `IngestAck.agent_thread_id` renvoyé au simulateur.

**Terminé quand :** le simulateur lance un pic et reçoit un `agent_thread_id` ; l'exécution apparaît dans `/api/v1/agent-executions/`.

---

## P4 — Abderrahmen Ben Naya

### T17 — Serveur MCP `CNAMQuotaMCP` (7 h)
**But :** critère 4.2 (1,25 pt). Avec `mcp` 2.x, le template tombait sur un faux serveur sans aucune erreur ; la version 1.30 est verrouillée.
- [x] 3 resources, 3 tools et 1 prompt, conformes au contrat ; données lues dans la base Django.
- [x] Service `mcp` dans la compose (transport streamable-http) ; plus d'appel direct à une fonction Python.

**Terminé quand :** l'inspecteur MCP liste les resources et tools ; chaque tool a un test.

### T18 — 3 skills Track 5 + tests (7 h)
- [x] `EpidemiologicalSurgeForecasterSkill`, `DuplicatePrescriptionAnomalySkill`, `ZKPatientEligibilityProverSkill`, avec une classe de base commune.
- [ ] Remplacer les 3 skills Track 1 du template ; aucun sel en dur. *(Nouvelles skills faites ; l'ancien `agent/skills/tunisovereign_skills.py` et `agent/langgraph_agent.py` restent tant que `grpc_service/server.py` du template les importe : à supprimer avec T12.)*

**Terminé quand :** `pytest` est vert pour les 3 skills.

### T19 — Agent LangGraph (14 h, difficile)
**But :** critère 4.1 (1,75 pt). Le template n'utilise **pas** LangGraph : c'est une fonction séquentielle qui plante.
- [x] `agent/graph.py` : `run_agent(...)` conforme au contrat ; `AgentState` typé.
- [x] Nœuds Intake (Darja léger) → Contexte MCP (via le **client** MCP) → Vérification ML → Garde de politique → ZK → Contrat.
- [x] Arête conditionnelle **re-planifier / plafonner** quand le quota est dépassé (la boucle).
- [x] Checkpoint PostgreSQL (`langgraph-checkpoint-postgres`) ; LLM Groq (`GROQ_MODEL`), Ollama en secours.
- [x] Écriture de `AgentLoopExecution` et `TransferOrder` ; appel de `anchor_transfer` (tant que T08 manque : statut `AWAITING_CHAIN`, engagement gardé dans la trace, **aucun faux tx_hash**).
- [x] `darja-intent` (REST) déclenche réellement l'agent.

**Terminé quand :** une anomalie déclenche l'agent ; la boucle se corrige au moins une fois ; un fil reprend grâce à son `thread_id` ; la trace est visible dans le dashboard.

---

## Publier le dépôt GitHub (B0) — étapes exactes

> Pas d'accès GitHub depuis cette machine : ni CLI `gh`, ni connecteur GitHub autorisé. Le dépôt est **prêt localement** mais **pas encore publié**.

1. Sur <https://github.com/new> : nom `tunihara-medguard`, visibilité **Private**, **sans** README, .gitignore ni licence.
2. Dans PowerShell :

   ```bash
   cd C:\Users\21626\Music\DS2_SOA\tunihara-medguard
   ```

   ```bash
   git remote add origin https://github.com/<votre-compte>/tunihara-medguard.git
   ```

   ```bash
   git push -u origin main
   ```

   ```bash
   git push origin week1
   ```

3. GitHub → *Settings* → *Collaborators* → inviter les 3 autres membres.
4. Vérifier sur GitHub qu'il n'y a **aucun** fichier `.env` dans la liste.
