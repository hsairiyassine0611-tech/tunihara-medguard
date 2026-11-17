**À :** homework.isg@gmail.com
**Objet :** [DS2 2026-2027 - Track #5] Tunihara-MedGuard - [Section : BI2 / BIS2] - [G__ : Nom1, Nom2, Nom3, Nom4]

---

Bonjour Monsieur Bayoudhi,

Veuillez trouver ci-dessous l'état d'avancement de la Week 1 de notre groupe (Track 5 — Tunihara-MedGuard).

**Code source :** en pièce jointe (`tunihara-medguard-week1.zip`). Lancement : `cp .env.example .env`, compléter les valeurs `change-me`, puis `docker compose up --build` (instructions détaillées en tête du README).

**Réalisé :**
1. **Socle Django 6 et Docker** : projet construit à partir du template officiel. `docker compose up` lance les 6 services : Django, PostgreSQL 16, Redis 7, Foundry Anvil, Streamlit et n8n. Le Dockerfile est passé en Python 3.13 (Django 6 exige Python ≥ 3.12), et les dépendances sont verrouillées.
2. **Modèles Track 5** : 11 modèles adaptés au domaine CNAM (`StakeholderUser` à 4 rôles, `Clinic`, `Medication`, `MedicationStock`, `Patient`, `Prescription`, `DispensationEvent`, `AnomalyAndForecastEvent`, `AgentLoopExecution`, `TransferOrder`, `OnChainZKReceipt`), avec `TextChoices`, index `Meta` et contraintes. L'identifiant CNAM des patients est stocké uniquement sous forme de hash.
3. **UML** : diagramme de classes (identique aux modèles) et diagramme de séquence du scénario « pic de dispensation → transfert inter-cliniques ancré on-chain », dans `docs/uml/`.
4. **Authentification JWT et RBAC** : register, login, refresh et me. Le token contient le rôle, le gouvernorat, la clinique et le wallet. Trois permissions par rôle (`IsClinicPharmacist`, `IsRegionalAuditor`, `IsNationalAdmin`). L'inscription publique ne permet pas de s'attribuer un rôle privilégié. Les secrets sont dans `.env`.
5. **API REST (DRF)** : 8 ressources sous `/api/v1/`, avec filtres, pagination, validation et codes HTTP adaptés (201, 400, 401, 403, 405, 409). La dispensation décrémente le stock de façon atomique ; l'endpoint `darja-intent` est protégé par JWT.
6. **Tests** : 24 tests pytest passent (modèles, sécurité, API). Les sorties réelles sont dans `docs/week1/preuves/`.

**En cours (prévu pour jeudi 19 novembre) :**
- API GraphQL Strawberry avec DataLoader ;
- service gRPC (proto3), adapté au Track 5 et branché sur la base, et simulateur de dispensations.

**Questions :**
1. Nous avons trouvé trois barèmes légèrement différents : la Table 3 du PDF, le README du template et les colonnes du fichier Excel des groupes. Lequel fait foi ?
2. Les colonnes `week1`, `week2` et `week3` du fichier Excel correspondent-elles à des contrôles hebdomadaires notés ?

Cordialement,
[Noms des 4 membres]
[Section, groupe]
