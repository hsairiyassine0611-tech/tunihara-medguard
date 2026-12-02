import os
import pandas as pd
import psycopg2

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = os.getenv("DB_NAME", "medguard_db")
DB_USER = os.getenv("DB_USER", "postgres")
DB_PASS = os.getenv("DB_PASSWORD", "postgres")

def load_events_from_db():
    conn = psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME, user=DB_USER, password=DB_PASS
    )
    query = "SELECT * FROM dispensation_events;"
    df = pd.read_sql(query, conn)
    conn.close()
    return df

def detect_anomalies(df):
    threshold = df["quantity"].mean() + (3 * df["quantity"].std())
    quantity_anomalies = df[df["quantity"] > threshold]
    print(f"[ANALYTICS] Evenements analyses : {len(df)}")
    print(f"[ANALYTICS] Anomalies de quantite detectees (> {threshold:.2f}) : {len(quantity_anomalies)}")
    return quantity_anomalies

if __name__ == "__main__":
    try:
        data = load_events_from_db()
        detect_anomalies(data)
    except Exception as e:
        print(f"Erreur lors de la detection : {e}")
