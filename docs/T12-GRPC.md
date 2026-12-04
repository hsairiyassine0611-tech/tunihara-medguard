# T12 — Service gRPC d'ingestion Tunihara-MedGuard (version corrigée)

Le serveur reçoit des paquets de dispensation par gRPC (client-streaming), vérifie le HMAC-SHA256,
écrit un `DispensationEvent` (avec `stock_after`) et met à jour `MedicationStock.quantity_on_hand`.
Aucune donnée patient dans les messages : clinique, médicament, quantité, date, signature.

## 1. Ce qui a été vérifié, et ce qui ne l'a pas été

Vérifié (exécuté) : 23 tests `pytest` passent. 19 tests utilisent un vrai serveur gRPC et un dépôt en mémoire ;
4 tests utilisent `DjangoRepository` sur une **copie de tes modèles** (SQLite). Une exécution complète
(serveur + `minimal_client --from-db`) a donné : 1000 paquets → `acceptés=1000 rejetés=0` ;
10 paquets dont 4 truqués → `acceptés=6 rejetés=4` ; sans `GRPC_HMAC_SECRET` le serveur refuse de démarrer.

**Pas encore vérifié** : l'exécution sur ta vraie base PostgreSQL et dans Docker. (Lu et compatible : `config/settings.py` déclare l'app `backend.tunisovereign_core` ; le dépôt retrouve les modèles par leur nom de classe, donc le chemin d'import n'a pas d'importance.)
Ces vérifications sont à faire à l'étape d'intégration (voir §5).

## 2. Contrat gRPC retenu

`protos/tunihara.proto` : package `medguard.v1`, service `MedGuardService`
(`StreamDispensation` en client-streaming, `EvaluateClinicShortage` unaire), champ `units_dispensed`.
Par rapport à ton fichier d'avant, deux champs ont été **ajoutés à la fin** : `IngestAck.anomaly_triggered = 5`
et `ClinicShortageResponse.current_stock = 4`. Les champs existants n'ont pas changé.

## 3. Fichiers du ZIP (chemins relatifs à la racine du dépôt, sans dossier parent)

| Fichier | Statut |
|---|---|
| `protos/tunihara.proto` | **à remplacer** (ton fichier local + 2 champs) |
| `grpc_service/server.py` | **à remplacer** (l'ancien serveur agricole `TelemetryIngestServicer` disparaît) |
| `grpc_service/__init__.py`, `hmac_utils.py`, `ingest.py`, `repository.py` | nouveaux |
| `scripts/gen_proto.py` | nouveau (génère les stubs sur Windows, Linux et Docker) |
| `simulator/__init__.py`, `simulator/minimal_client.py` | nouveaux (`tunisian_simulator.py` n'est pas touché) |
| `backend/tests_grpc/` (3 fichiers) | nouveaux |
| `docs/T12-GRPC.md` | nouveau (ce guide) |

Ne sont **jamais commités** : `grpc_service/tunihara_pb2.py` et `grpc_service/tunihara_pb2_grpc.py`
(ils dépendent de la version de grpcio-tools ; le projet fixe 1.85.1 et ton PC a 1.86.0).

## 4. Comportements à connaître

- HMAC-SHA256 sur `clinic_code|medication_code|units_dispensed|iso_timestamp`, secret `GRPC_HMAC_SECRET`,
  comparaison `hmac.compare_digest` (temps constant). Pas de valeur par défaut : sans secret, le serveur refuse de démarrer.
- Un paquet est rejeté pour : `bad_signature`, `invalid_quantity` (≤ 0), `bad_timestamp`, `unknown_clinic`,
  `unknown_medication`, `unknown_stock` (couple sans ligne de stock). Un rejet ne bloque pas le reste du flux ;
  `IngestAck.message` indique les raisons (ex. `bad_signature=4`).
- Dispensation supérieure au stock : **acceptée**, `units_dispensed` reste tel que reçu, `stock_after` et le stock valent 0.
  Le stock ne devient jamais négatif.
- Chaque paquet : une transaction, `select_for_update()` sur le stock, `stock_after` calculé avant l'écriture.
- Runway = stock / `avg_daily_dispensation_14d` : `< 5 j` CRITICAL, `< 10 j` MEDIUM, sinon LOW ;
  moyenne absente ou 0 → LOW et runway 9999.

## 5. Intégration (à faire une étape à la fois)

Depuis la racine du projet, sur la branche `feat/t12-grpc` de ton fork `lobna-lab/tunihara-medguard` :

1. Sauvegarder l'ancien serveur (hors du dépôt) : `Copy-Item grpc_service\server.py $HOME\Desktop\server_agricole_backup.py`
2. Extraire le ZIP dans un dossier temporaire, puis copier son contenu à la racine (remplace `server.py` et `tunihara.proto`).
3. Générer les stubs : `python scripts/gen_proto.py` → doit afficher `Stubs générés dans grpc_service/`.
4. Vérifier que le projet trouve ses modèles : `Select-String -Path config\settings.py,pytest.ini,manage.py -Pattern "tunisovereign_core|DJANGO_SETTINGS"`.
5. Tests sans base de données (Windows) :
   `$env:GRPC_HMAC_SECRET="un-secret-long-de-test"` puis `python -m pytest backend/tests_grpc/test_grpc_ingest.py -q` → 19 passed.
6. Configuration (avec P1, qui gère ces fichiers — **le prévenir avant de pousser**) :
   - `.env.example` : ajouter `GRPC_HMAC_SECRET=change-me-long-random-string` et `GRPC_PORT=50051` ; mettre la vraie valeur dans `.env`.
   - `.gitignore` : ajouter `grpc_service/tunihara_pb2.py` et `grpc_service/tunihara_pb2_grpc.py`.
   - `docker-compose.yml` : ajouter ce service (adapté à ton vrai fichier : services `db`, `redis`, `web` confirmés ; `web` applique les migrations au démarrage) :
     ```yaml
       grpc:
         build: .
         command: sh -c "python scripts/gen_proto.py && python -m grpc_service.server"
         env_file: .env
         environment:
           POSTGRES_HOST: db
           REDIS_URL: redis://redis:6379/0
         volumes:
           - .:/app
         ports:
           - "50051:50051"
         depends_on:
           db:
             condition: service_healthy
           web:
             condition: service_started
     ```
7. Docker :
   ```
   docker compose up -d --build
   docker compose exec web python manage.py seed_medguard
   docker compose exec grpc python -m simulator.minimal_client --from-db --count 1000     # acceptés=1000 rejetés=0
   docker compose exec grpc python -m simulator.minimal_client --from-db --count 10 --bad 4 # acceptés=6 rejetés=4
   docker compose exec web pytest backend/tests_grpc -q                                   # 23 passed
   ```
   (L'existence de la commande `seed_medguard` reste à confirmer dans le dépôt.)
   Si le serveur démarre avant la fin des migrations : `docker compose restart grpc`.

## 6. Contrat pour les autres

- **P1** : lit `DispensationEvent` et `MedicationStock.quantity_on_hand` (dashboard, GraphQL).
- **T14** : calcule `avg_daily_dispensation_14d` ; `EvaluateClinicShortage` l'utilise déjà.
- **T16 + P4** : `build_server(..., on_batch_done=fn)` ; `fn(accepted_count)` retourne `(anomaly_triggered, agent_thread_id)`,
  recopiés dans `IngestAck.anomaly_triggered` et `IngestAck.agent_thread_id`. Par défaut : `(False, "")`.

## 7. Limites connues et points pour l'oral

- **Pas de protection anti-rejeu** : un paquet valide renvoyé deux fois est accepté deux fois.
- Canal gRPC non chiffré (`insecure_port`) : acceptable en démo locale, à remplacer par TLS en production.
- Pourquoi `hmac.compare_digest` : comparaison en temps constant. Pourquoi client-streaming : un seul aller-retour
  pour N paquets, sur HTTP/2 binaire. Pourquoi `select_for_update` : deux paquets simultanés ne doivent pas lire le même stock.
