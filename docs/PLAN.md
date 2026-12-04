# Plan et répartition — Tunihara-MedGuard (Track 5)

> DS2 2026–2027 · Rendu **mardi 8 décembre 2026, 23h59** (envoi visé : 20h) · Soutenances du 9 au 11 décembre.
> Plan établi le **25 novembre 2026** à partir de l'état réel du dépôt. Les étapes détaillées sont dans `RESTE-A-FAIRE.md`.

## 1. But du projet

Plateforme qui protège les malades chroniques CNAM (diabète, hypertension, cancer…) contre les ruptures de médicaments.

Le flux visé :
1. Les cliniques envoient leurs dispensations en **gRPC**.
2. Un **détecteur ML** repère les pics (> 3σ sur la moyenne mobile de 14 jours) et les ruptures imminentes (stock pour moins de 5 jours).
3. Un **agent LangGraph** cherche un surplus dans une clinique voisine, via le serveur **MCP `CNAMQuotaMCP`**, et propose un **ordre de transfert**.
4. Cet ordre est ancré sur une **blockchain locale (Anvil)** par un engagement cryptographique, sans révéler aucun diagnostic.
5. Un **dashboard Streamlit** affiche le tout, et **n8n** envoie les alertes.

## 2. État actuel

### Faits (vérifiés dans le dépôt)

| Élément | Preuve |
|---|---|
| Socle Django 6 + Docker Compose (6 services), Python 3.13, dépendances verrouillées | commit `ce0080c`, `docs/week1/preuves/01-docker-compose-ps.txt` |
| 11 modèles Track 5, admin, commande `seed_medguard` | commit `94a8890` |
| JWT (register / login / refresh / me) et 3 permissions par rôle | commit `9a84f71` |
| API REST `/api/v1/` : 8 ressources, filtres, pagination, codes 201/400/401/403/405/409 | commit `a44aa27`, `docs/week1/preuves/03-appels-api.txt` |
| 24 tests pytest qui passent (au 17/11) | `docs/week1/preuves/02-pytest.txt` |
| UML de classes et de séquence en Mermaid | `docs/uml/` |
| Zip Week 1 préparé, tag Git `week1` | `../tunihara-medguard-week1.zip` |

### Suppositions (non vérifiées)

- Le mail Week 1 a bien été envoyé au prof (un brouillon existait).
- Aucun membre n'a de travail en cours **en dehors** de ce dépôt. Si quelqu'un en a, il faut l'intégrer avant de commencer sa tâche.
- La correspondance entre les membres et les domaines (section 4) reprend les rôles M1 à M4 de `PLAN.md` ; vous pouvez échanger des blocs entiers entre vous.
- Les durées sont des estimations pour un niveau débutant, en heures de travail effectif.

### Informations manquantes

- **Réponse du prof** sur le barème qui fait foi (PDF, README du template ou Excel).
- **Dépôt GitHub** : il n'existe pas encore, donc **les autres membres ne peuvent pas collaborer**. C'est le blocage n° 1.
- **Numéro de groupe** (G7 ou G11 en BI2) pour l'objet du mail final.
- **Clés Groq** des membres.
- Le rendu Mermaid des UML n'a pas été vérifié visuellement.

### Retard

Nous sommes le 25 novembre, soit la fin de la Week 2 du calendrier officiel. Or GraphQL et gRPC (fin de Week 1) et toute la Week 2 restent à faire. Le calendrier ci-dessous compresse ce qui reste en 11 jours, avec un gel des fonctionnalités le **5 décembre**.

## 3. Contrats partagés (à respecter pour avancer en parallèle)

Chacun code contre ces interfaces, avec un **bouchon** (fausse implémentation qui renvoie une valeur fixe) tant que la vraie n'est pas prête. Toute modification d'un contrat passe par une PR relue par le membre qui l'utilise.

| Contrat | Fourni par | Utilisé par | Signature |
|---|---|---|---|
| Modèles Django | (fait) | tous | `backend/tunisovereign_core/models.py` : figés, toute modification passe par une PR relue |
| Détection ML | P3 | P3 (gRPC), P4 | `backend/tunisovereign_core/ml_anomaly.py` : `evaluate_dispensation(event: DispensationEvent) -> AnomalyAndForecastEvent \| None` |
| Lancement de l'agent | P4 | P3 (gRPC), REST `darja-intent` | `agent/graph.py` : `run_agent(trigger: str, anomaly_id: int \| None = None, execution_id: int \| None = None) -> AgentLoopExecution` |
| Outils MCP | P4 | P4 (agent), P2 | `cnam://governorate/{gov}/quota-policy`, `cnam://clinic/{code}/stock`, `cnam://medicines/critical-shortages` · `find_inter_clinic_surplus(medication_code, governorate, units_needed)`, `compute_transfer_allocation(...)`, `check_cnam_quota(units, max_quota)` |
| Ancrage on-chain | P2 | P4 (nœud « Contrat » de l'agent) | `contracts/ledger_client.py` : `anchor_transfer(order: TransferOrder, commitment: str, public_inputs: dict) -> OnChainZKReceipt` (l'engagement est calculé par `ZKPatientEligibilityProverSkill` de P4 ; l'agent l'appelle automatiquement dès que le module existe) |
| Événements temps réel | P1 | P1 (dashboard) | Endpoint SSE `/events/` qui pousse `{"type": "anomaly" \| "agent" \| "receipt", "id": ...}` |
| Message gRPC | P3 | P3 (simulateur), P1 (doc) | `protos/tunisovereign.proto` : `DispensationPacket`, `StreamDispensation`, `EvaluateClinicShortage` |

## 4. Répartition

La charge est équilibrée en heures **et** en difficulté. P4 a le moins d'heures, mais les deux tâches les plus difficiles (l'agent). Chacun possède **un point d'intégration**, pour que personne ne fasse seul toute l'intégration.

| Personne | Domaine | Travaux | Heures | Difficulté | Son point d'intégration |
|---|---|---|---|---|---|
| **P1 — Yassine Hsairi** | Backend, temps réel, dashboard | T01, T02, T03, T04, T05 | ≈ 31 h | moyenne | Dashboard + `docker compose up` final |
| **P2 — Nedhir Souissi** | UML, blockchain, ZK, n8n, livrables | T06, T07, T08, T09, T10, T11 | ≈ 29 h | moyenne, 1 tâche difficile | Agent → blockchain (T08) |
| **P3 — Lobna Habachi** | Télémétrie gRPC et ML | T12, T13, T14, T15, T16 | ≈ 31 h | moyenne, 1 tâche difficile | gRPC → ML → agent (T16) |
| **P4 — Abderrahmen Ben Naya** | MCP, skills, agent LangGraph | T17, T18, T19 | ≈ 28 h | élevée, 2 tâches difficiles | Agent ↔ MCP et skills (T19) |

| # | Travail | Personne | Heures | Difficulté | Dépend de |
|---|---|---|---|---|---|
| T01 | GraphQL strawberry-django + DataLoader | P1 | 7 | ●● | — |
| T02 | SSE (Channels) + worker Celery | P1 | 6 | ●● | — |
| T03 | Dashboard Streamlit (4 panneaux) | P1 | 10 | ●● | T01 ou REST ; contrat SSE |
| T04 | Docker Compose final + README | P1 | 5 | ● | tous (fin) |
| T05 | Tableau des métriques et captures pour les slides | P1 | 3 | ● | T15, T03 |
| T06 | Relecture et appropriation des UML | P2 | 2 | ● | — |
| T07 | Contrat Solidity + tests Forge + déploiement Anvil | P2 | 6 | ●● | — |
| T08 | Client Web3 réel + engagement ZK + reçus | P2 | 5 | ●●● | T07 |
| T09 | Workflows n8n (entrant et sortant) | P2 | 5 | ●● | contrat SSE ou webhook |
| T10 | Slides (.pptx et .pdf) | P2 | 6 | ● | T05 |
| T11 | Script et tournage de la vidéo | P2 | 5 | ● | gel du 5/12 |
| T12 | gRPC Track 5 : proto, servicer en base, simulateur minimal | P3 | 8 | ●● | — |
| T13 | Simulateur réaliste avec anomalies étiquetées | P3 | 6 | ●● | T12 |
| T14 | Détecteur ML : Z-score 14 j + runway + IsolationForest | P3 | 8 | ●●● | T13 (données) |
| T15 | Banc d'évaluation Precision / Recall / F1 | P3 | 4 | ●● | T14 |
| T16 | Chaîne gRPC → ML → agent | P3 | 5 | ●● | T14 ; contrat `run_agent` |
| T17 | Serveur MCP `CNAMQuotaMCP` | P4 | 7 | ●● | — |
| T18 | 3 skills Track 5 + tests | P4 | 7 | ●● | contrat ML |
| T19 | Agent LangGraph (StateGraph, boucle, checkpoint, Groq, MCP) | P4 | 14 | ●●● | T17, T18 ; bouchons pour ML et blockchain |

## 5. Calendrier

| Période | Objectif | Jalon vérifiable |
|---|---|---|
| **Mer 25 (soir)** | Dépôt GitHub créé, 4 clones, contrats de la section 3 relus ensemble (30 min) | Chacun a une branche `feature/Txx-...` |
| **Mer 25 → Ven 27** | T01, T02, T06, T07, T12, T13, T17 | GraphQL + gRPC fonctionnent (fin de la Week 1) ; contrat déployé sur Anvil |
| **Sam 28 → Lun 30** | T08, T09, T14, T15, T18, début de T03 et T19 | Un pic injecté crée une anomalie CRITICAL ; F1 calculé ; une vraie transaction |
| **Mar 1 → Jeu 3** | T16, T19, T03 | **Boucle complète** : simulateur → anomalie → agent → transfert → tx_hash → dashboard |
| **Ven 4 → Sam 5** | T04, T05, T10, corrections | `docker compose up` depuis un clone vierge ; **gel le 5/12 au soir** |
| **Dim 6** | T11 (vidéo) | Vidéo de 5 à 10 min |
| **Lun 7** | Oral blanc : chacun présente un module qu'il n'a pas codé | Tout le monde répond aux 10 questions de `../PLAN.md` |
| **Mar 8** | Zip, slides, vidéo, envoi avant 20h | Mail envoyé |

**Ordre de coupe si le retard persiste** (du premier sacrifié au dernier) : le cron n8n entrant → Celery (garder les signaux) → WebSocket (garder SSE) → l'interruption d'approbation humaine. **Ne jamais couper** : les 3 protocoles, le vrai LangGraph, le vrai MCP, les 3 skills testés, le F1, le vrai tx_hash.

## 6. Règles d'équipe

- **Une branche et une PR par travail**, relue par **une autre personne**, qui doit savoir l'expliquer avant de cliquer sur *merge*.
- `main` doit toujours passer `docker compose exec web pytest -q`.
- Chaque dossier `travail/personne-N/Txx-.../` sert à vos notes et brouillons pour ce travail. Le **code** va dans l'arborescence du projet (`backend/`, `agent/`, `contracts/`…).
- **Revues croisées** les 27 novembre, 3 décembre et 7 décembre.
- Ne jamais commiter `.env`, une clé Groq ou une clé privée réelle.
