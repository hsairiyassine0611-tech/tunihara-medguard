"""Détecteur d'anomalies Tunihara-MedGuard (P3 : T14 et T15).

Organisation :
  features.py   agrégation journalière, moyenne mobile 14 j, z-score, runway, doubles dispensations
  detector.py   règles de sévérité et de type (sujet DS2, tableau 2, Track 5) + IsolationForest
  evaluation.py Precision / Recall / F1, matrices de confusion, rapport dans docs/metrics/

Ces trois modules n'importent PAS Django : ils fonctionnent sur des DataFrames pandas,
ce qui permet de les tester seuls et d'évaluer le détecteur hors ligne. La liaison avec la base
(contrat `evaluate_dispensation`) est dans `backend/tunisovereign_core/ml_anomaly.py`.
"""
