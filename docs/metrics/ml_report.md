# Évaluation du détecteur d'anomalies (T15)

> Généré par `python manage.py evaluate_detector` — ne pas modifier à la main.

## Données

- Scénario T13 : graine **42**, du **2026-01-05** sur **120 jours**, 12 cliniques × 8 médicaments (hiver grippal et ramadan 2026 inclus).
- Jours évalués : **9504** (hors 21 jours de chauffe), dont **68** anormaux.
- Étiquettes évaluées : Double presc. = 14, Pic épid. = 26, Accaparement = 18, Normal = 9436, Rupture = 10.
- IsolationForest : 200 arbres, contamination = 0.01 (≈ part attendue de jours anormaux), graine 42.
- Une **alerte** = au moins une anomalie CRITICAL, ou une double prescription. La bande MEDIUM du z-score (1,8σ à 3σ) est une surveillance : elle est enregistrée en base mais ne compte pas comme une détection.

## 1. Anormal ou normal ? Comparaison des trois détecteurs

| Détecteur | Precision | Recall | F1 | VP | FP | FN |
|---|---|---|---|---|---|---|
| Z-score seul (z > 3σ) | 0.73 | 0.69 | **0.71** | 47 | 17 | 21 |
| IsolationForest | 0.54 | 0.76 | **0.63** | 52 | 44 | 16 |
| Détecteur complet (production) | 0.75 | 0.99 | **0.85** | 67 | 22 | 1 |

## 2. Scores par type d'anomalie (détecteur complet)

| Type | Precision | Recall | F1 | Jours réels |
|---|---|---|---|---|
| Pic épid. (`EPIDEMIC_SURGE`) | 1.00 | 0.96 | **0.98** | 26 |
| Accaparement (`HOARDING`) | 0.51 | 1.00 | **0.68** | 18 |
| Double presc. (`DUPLICATE_PRESCRIPTION`) | 0.88 | 1.00 | **0.93** | 14 |
| Rupture (`STOCKOUT_RISK`) | 0.77 | 1.00 | **0.87** | 10 |
| **Moyenne (macro)** | 0.79 | 0.99 | **0.87** | |

## 3. Taux de détection par type réel

Part des jours anormaux de chaque type signalés par chaque détecteur (sans tenir compte du type).

| Type réel | Z-score seul | IsolationForest | Détecteur complet |
|---|---|---|---|
| Pic épid. | 96% | 100% | 96% |
| Accaparement | 100% | 100% | 100% |
| Double presc. | 29% | 57% | 100% |
| Rupture | 0% | 0% | 100% |

## 4. IsolationForest : sensibilité à la contamination

La contamination fixe la part de jours qu'IsolationForest déclare anormaux. Elle n'est pas apprise : c'est une hypothèse. La régler sur les étiquettes serait tricher ; on garde la part attendue.

| Contamination | Precision | Recall | F1 | Alertes |
|---|---|---|---|---|
| 0.005 | 0.96 | 0.68 | 0.79 | 48 |
| 0.01 | 0.54 | 0.76 | 0.63 | 96 |
| 0.02 | 0.28 | 0.78 | 0.41 | 191 |
| 0.04 | 0.14 | 0.79 | 0.24 | 381 |

## 5. Matrices de confusion

![Détecteur complet](confusion_detecteur_complet.svg)

![Z-score seul](confusion_zscore.svg) ![IsolationForest](confusion_isolation_forest.svg)

## 6. Lecture

- Le **z-score seul** (F1 0.71) ne voit que les hausses de volume : il détecte 29% des doubles prescriptions (volume presque normal) et 0% des ruptures (c'est le stock qui baisse, pas la demande).
- **IsolationForest** (F1 0.63) combine plusieurs variables sans étiquettes, mais ne dit pas de quel type d'anomalie il s'agit, et son nombre d'alertes dépend d'une contamination choisie à l'avance. Il voit mal les ruptures (0%) : un stock bas est une situation fréquente et peu « isolée ».
- Le **détecteur complet** (F1 0.85) ajoute la règle du runway (< 5 jours) et la détection des doubles dispensations, et donne le type. Type le plus difficile : Accaparement (F1 0.68) ; les faux positifs restants sont surtout des jours normaux un peu au-dessus de 3σ dans une seule clinique, donc classés « accaparement ».
- En production, IsolationForest reste un **second avis** : son score est enregistré dans chaque `AnomalyAndForecastEvent` (champ `isolation_forest_score`, > 0 = atypique).

## 7. Choix de conception validés avec ce banc

La première version (z-score brut, doublons à 5 min, bande MEDIUM comptée comme alerte) avait un F1 de 0,25 lors des premiers essais (graine 11, 70 jours) : beaucoup trop de fausses alertes. Chaque correction ci-dessous a été gardée parce qu'elle améliorait le F1 sur ce banc :

1. **Doubles prescriptions** : fenêtre de 2 minutes et au moins 3 paires (sinon le hasard du trafic normal crée des « doublons »).
2. **Rythme de la semaine** : le z-score est calculé sur les unités divisées par l'indice du jour (lundi ≈ 1,25, dimanche ≈ 0,6), sinon chaque lundi déclenche une alerte.
3. **Bande MEDIUM = surveillance**, pas alerte (≈ 4 % des jours normaux y tombent par construction).
4. **Plancher de Poisson** : écart-type ≥ √moyenne, car un écart-type estimé sur 14 jours est parfois petit par hasard.
5. **Référence robuste** : un jour CRITICAL est exclu de la moyenne des jours suivants, sinon un pic épidémique de plusieurs jours s'efface lui-même dès le 2e jour.
6. **Priorité des types** : épidémie (plusieurs cliniques en hausse) > double prescription (les doublons expliquent la hausse d'une seule clinique) > accaparement > rupture.

Contrôle anti sur-ajustement : les réglages ont été faits sur les graines 11 et 42 ; sur les graines 7 et 2027, jamais utilisées pour régler, le F1 du détecteur complet reste de 0,85 et 0,83.
