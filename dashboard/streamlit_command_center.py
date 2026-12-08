"""Dashboard Streamlit de Tunihara-MedGuard (http://localhost:8501) — T03.

À QUOI SERT CE FICHIER (côté métier)
    C'est l'écran de pilotage que verront la CNAM et le jury : l'état des stocks de
    médicaments chroniques par gouvernorat, les alertes de rupture, les décisions de
    l'agent IA et les preuves blockchain des transferts.

CONTENU (T03 terminé)
    - Connexion avec un compte de démo -> token JWT (comme Bruno).
    - Client GraphQL qui envoie les requêtes avec ce token.
    - Résumé : rôle, gouvernorat, nombre de cliniques et de stocks.
    - Panneau 1 : carte des gouvernorats colorée selon le risque de rupture.
    - Panneau 2 : jours de stock restants par clinique + fil des alertes ML (rôles d'audit).
    - Panneau 3 : inspecteur des décisions de l'agent IA (rôles d'audit).
    - Panneau 4 : vérificateur de transactions sur la blockchain Anvil.
    - Direct : un écouteur branché sur /events/ (T02) recharge la page à chaque nouvel événement.

LIAISONS AVEC LES AUTRES FICHIERS
    - security.py (via POST /api/auth/login/ et GET /api/auth/me/) : fournit le token JWT.
    - schema_graphql.py (via POST /graphql/, T01) : toutes les données affichées.
    - events.py (via /events/, T02) : la mise à jour en direct (event_listener + live_status).
    - api_rest.py (via /api/v1/agent-executions/ et /api/v1/zk-receipts/) : panneaux 3 et 4.
    - Anvil (via Web3, WEB3_RPC_URL) : relecture des transactions écrites par contracts/ (P2).
    - docker-compose.yml : MEDGUARD_API_URL (Django) et WEB3_RPC_URL (Anvil) vus depuis Docker.
"""
import json
import os
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pandas as pd
import plotly.express as px
import streamlit as st

# Adresse de Django. Dans Docker : http://web:8000 (nom du service). Sur le PC : localhost.
API_URL = os.environ.get("MEDGUARD_API_URL", "http://localhost:8000").rstrip("/")

# Comptes créés par seed_medguard (mot de passe = DEMO_USER_PASSWORD du fichier .env).
DEMO_ACCOUNTS = {
    "pharmacien_tunis": "Pharmacien (clinique TUN-CNAM-01)",
    "auditeur_sfax": "Auditeur CNAM régional (Sfax)",
    "admin_national": "Administrateur national",
}

st.set_page_config(page_title="Tunihara-MedGuard", page_icon="💊", layout="wide")
# Streamlit declares lang="en": the browser then auto-translates this French page, rewrites React's text
# nodes and React crashes ("removeChild ... n'est pas un enfant"). Mark the page French and untranslatable.
st.html("<script>const d = window.parent.document.documentElement; d.lang = 'fr'; d.setAttribute('translate', 'no');"
        "d.classList.add('notranslate');</script>", unsafe_allow_javascript=True)


# =================================================================================
# CLIENT API — parle à Django avec le token JWT
# =================================================================================
class SessionExpired(Exception):
    """Le token JWT n'est plus valide (expiré au bout de 30 min) : il faut se reconnecter."""


def login(username: str, password: str) -> str | None:
    """POST /api/auth/login/ -> renvoie le token « access », ou None si identifiants faux."""
    r = httpx.post(f"{API_URL}/api/auth/login/", json={"username": username, "password": password}, timeout=10)
    return r.json()["access"] if r.status_code == 200 else None


def api_get(path: str) -> dict:
    """GET sur l'API REST avec le token (ex. /api/auth/me/)."""
    r = httpx.get(f"{API_URL}{path}", headers=_auth_headers(), timeout=10)
    if r.status_code == 401:
        raise SessionExpired
    r.raise_for_status()
    return r.json()


def api_post(path: str) -> httpx.Response:
    """POST sans corps sur l'API REST avec le token (ex. approuver un ordre de transfert)."""
    r = httpx.post(f"{API_URL}{path}", headers=_auth_headers(), timeout=60)  # l'ancrage blockchain prend du temps
    if r.status_code == 401:
        raise SessionExpired
    return r


def graphql(query: str, variables: dict | None = None) -> dict:
    """Envoie une requête à /graphql/ (T01) avec le token et renvoie la partie « data ».

    Une erreur GraphQL (ex. droit refusé) est affichée à l'écran au lieu de faire planter la page.
    """
    r = httpx.post(f"{API_URL}/graphql/", json={"query": query, "variables": variables or {}},
                   headers=_auth_headers(), timeout=15)
    body = r.json()
    errors = body.get("errors") or []
    if any("Authentification requise" in e.get("message", "") for e in errors):
        raise SessionExpired
    for e in errors:
        st.warning(f"GraphQL : {e['message']}")
    return body.get("data") or {}


def _auth_headers() -> dict:
    return {"Authorization": f"Bearer {st.session_state['token']}"}


# =================================================================================
# PAGE DE CONNEXION
# =================================================================================
def login_page() -> None:
    st.title("💊 Tunihara-MedGuard")
    st.caption("Garde prédictive des médicaments chroniques CNAM — DS2 2026-2027, Track 5")
    with st.form("login"):
        username = st.selectbox("Compte de démo", list(DEMO_ACCOUNTS), format_func=lambda u: f"{u} — {DEMO_ACCOUNTS[u]}")
        password = st.text_input("Mot de passe (DEMO_USER_PASSWORD du fichier .env)", type="password")
        submitted = st.form_submit_button("Se connecter")
    if submitted:
        try:
            token = login(username, password)
        except httpx.HTTPError:
            st.error(f"Impossible de joindre l'API Django ({API_URL}). Le conteneur « web » tourne-t-il ?")
            return
        if token is None:
            st.error("Identifiants incorrects.")
            return
        st.session_state["token"] = token  # gardé pendant la session du navigateur
        st.rerun()


def logout() -> None:
    st.session_state.pop("token", None)
    st.rerun()


# =================================================================================
# PANNEAU 1 — CARTE DES GOUVERNORATS (étape 3)
# =================================================================================
# Centre approximatif de chaque gouvernorat (latitude, longitude). Les clés sont les
# valeurs du champ « governorate » de models.py (Governorate TextChoices).
GOVERNORATE_COORDS = {
    "Tunis": (36.80, 10.18), "Ariana": (36.86, 10.19), "Ben_Arous": (36.75, 10.23),
    "Manouba": (36.81, 10.10), "Nabeul": (36.45, 10.73), "Zaghouan": (36.40, 10.14),
    "Bizerte": (37.27, 9.87), "Beja": (36.73, 9.18), "Jendouba": (36.50, 8.78),
    "Kef": (36.17, 8.70), "Siliana": (36.08, 9.37), "Sousse": (35.83, 10.64),
    "Monastir": (35.77, 10.83), "Mahdia": (35.50, 11.06), "Sfax": (34.74, 10.76),
    "Kairouan": (35.68, 10.10), "Kasserine": (35.17, 8.83), "Sidi_Bouzid": (35.04, 9.48),
    "Gabes": (33.88, 10.10), "Medenine": (33.35, 10.50), "Tataouine": (32.93, 10.45),
    "Gafsa": (34.43, 8.78), "Tozeur": (33.92, 8.13), "Kebili": (33.70, 8.97),
}

CRITICAL_DAYS = 5   # Table 2 du sujet : moins de 5 jours de stock = CRITICAL
WATCH_DAYS = 10     # entre 5 et 10 jours : à surveiller

# Couleurs du risque, de la plus grave à la moins grave.
RISK_COLORS = {"Critique (< 5 j)": "#d62728", "À surveiller (5–10 j)": "#ff7f0e", "Normal (≥ 10 j)": "#2ca02c"}


def risk_level(min_runway: float | None) -> str:
    """Niveau de risque d'un gouvernorat d'après son stock le plus proche de la rupture."""
    if min_runway is not None and min_runway < CRITICAL_DAYS:
        return "Critique (< 5 j)"
    if min_runway is not None and min_runway < WATCH_DAYS:
        return "À surveiller (5–10 j)"
    return "Normal (≥ 10 j)"


def governorate_table(clinics: list[dict]) -> pd.DataFrame:
    """Agrège les données GraphQL par gouvernorat : nb de cliniques, stocks critiques, pire stock."""
    rows = []
    for gov in sorted({c["governorate"] for c in clinics}):
        gov_clinics = [c for c in clinics if c["governorate"] == gov]
        stocks = [s for c in gov_clinics for s in c["stocks"]]
        runways = [s["runwayDays"] for s in stocks if s["runwayDays"] is not None]
        worst = min(stocks, key=lambda s: s["runwayDays"] if s["runwayDays"] is not None else 1e9, default=None)
        lat, lon = GOVERNORATE_COORDS.get(gov, (None, None))
        rows.append({
            "Gouvernorat": gov.replace("_", " "),
            "lat": lat, "lon": lon,
            "Cliniques": len(gov_clinics),
            "Stocks critiques": sum(r < CRITICAL_DAYS for r in runways),
            "Stocks à surveiller": sum(CRITICAL_DAYS <= r < WATCH_DAYS for r in runways),
            "Jours min.": min(runways) if runways else None,
            "Médicament le plus exposé": worst["medication"]["dciName"] if worst else "—",
            "Risque": risk_level(min(runways) if runways else None),
        })
    return pd.DataFrame(rows)


def map_panel(clinics: list[dict]) -> None:
    """Carte de la Tunisie : un point par gouvernorat couvert, couleur = risque, taille = nb de cliniques."""
    st.subheader("🗺️ Carte des gouvernorats — risque de rupture")
    df = governorate_table(clinics)
    if df.empty:
        st.info("Aucune clinique à afficher.")
        return

    fig = px.scatter_map(
        df.dropna(subset=["lat"]), lat="lat", lon="lon",
        color="Risque", color_discrete_map=RISK_COLORS,
        category_orders={"Risque": list(RISK_COLORS)},
        size="Cliniques", size_max=28,
        hover_name="Gouvernorat",
        hover_data={"lat": False, "lon": False, "Cliniques": True, "Stocks critiques": True,
                    "Jours min.": True, "Médicament le plus exposé": True},
        zoom=5.3, center={"lat": 34.2, "lon": 9.6}, height=560,
        map_style="carto-positron",
    )
    fig.update_layout(margin={"l": 0, "r": 0, "t": 0, "b": 0}, legend_title_text="Risque")
    left, right = st.columns([3, 2])
    left.plotly_chart(fig, width="stretch")
    right.dataframe(
        df[["Gouvernorat", "Cliniques", "Stocks critiques", "Stocks à surveiller", "Jours min.", "Médicament le plus exposé"]]
        .sort_values(["Stocks critiques", "Jours min."], ascending=[False, True]),
        hide_index=True, width="stretch",
    )
    st.caption("« Jours min. » = stock le plus proche de la rupture dans le gouvernorat "
               "(quantité ÷ moyenne délivrée par jour sur 14 jours).")


# =================================================================================
# PANNEAU 2 — STOCKS ET ALERTES (étape 4)
# =================================================================================
# Rôles qui voient les alertes (mêmes règles que CanReadAudit dans schema_graphql.py).
AUDIT_ROLES = {"REGIONAL_AUDITOR", "NATIONAL_ADMIN", "AGENT_SERVICE"}

SEVERITY_COLORS = {"CRITICAL": "#d62728", "MEDIUM": "#ff7f0e", "LOW": "#2ca02c"}

ANOMALIES_QUERY = """
query ($severity: String, $limit: Int!) {
  anomalies(severity: $severity, limit: $limit) {
    detectedAt anomalyType severity zScore isolationForestScore stockRunwayDays forecastedDeficit24h
    clinic { code name governorate }
    medication { dciName }
  }
}
"""


def stocks_panel(clinics: list[dict]) -> None:
    """Jours de stock restants par médicament, pour une clinique choisie.

    Métier : le pharmacien ou l'auditeur voit tout de suite quel médicament va manquer
    en premier. Lignes de seuil : 5 jours (critique) et 10 jours (à surveiller).
    """
    st.subheader("📦 Stocks par clinique — jours restants avant rupture")
    if not clinics:
        st.info("Aucune clinique à afficher.")
        return

    # Choix de la clinique : par défaut, celle qui a le stock le plus proche de la rupture.
    def worst_runway(c):
        return min((s["runwayDays"] for s in c["stocks"] if s["runwayDays"] is not None), default=1e9)

    ordered = sorted(clinics, key=worst_runway)
    labels = {c["code"]: f"{c['code']} — {c['name']} ({c['governorate'].replace('_', ' ')})" for c in ordered}
    code = st.selectbox("Clinique", list(labels), format_func=labels.get)
    clinic = next(c for c in ordered if c["code"] == code)

    df = pd.DataFrame([{
        "Médicament": s["medication"]["dciName"],
        "Jours restants": s["runwayDays"],
        "Quantité en stock": s["quantityOnHand"],
        "Risque": risk_level(s["runwayDays"]),
    } for s in clinic["stocks"]]).sort_values("Jours restants", na_position="last")

    fig = px.bar(df, x="Jours restants", y="Médicament", orientation="h",
                 color="Risque", color_discrete_map=RISK_COLORS,
                 category_orders={"Risque": list(RISK_COLORS), "Médicament": list(df["Médicament"])},
                 hover_data={"Quantité en stock": True}, height=380)
    fig.add_vline(x=CRITICAL_DAYS, line_dash="dash", line_color=RISK_COLORS["Critique (< 5 j)"],
                  annotation_text="5 j : critique", annotation_position="top")
    fig.add_vline(x=WATCH_DAYS, line_dash="dot", line_color=RISK_COLORS["À surveiller (5–10 j)"],
                  annotation_text="10 j", annotation_position="top")
    fig.update_layout(margin={"l": 0, "r": 0, "t": 30, "b": 0}, legend_title_text="Risque")
    st.plotly_chart(fig, width="stretch")


def alerts_panel(role: str) -> None:
    """Fil des alertes du détecteur ML (P3) : réservé aux rôles d'audit, comme dans l'API."""
    st.subheader("🚨 Alertes de rupture (détecteur ML)")
    if role not in AUDIT_ROLES:
        # Même règle que l'API (403 en REST, refus en GraphQL) : on l'explique au lieu d'afficher une erreur.
        st.info("🔒 Les alertes régionales sont réservées aux auditeurs CNAM, à l'admin national "
                "et à l'agent IA. Connecte-toi avec « auditeur_sfax » ou « admin_national ».")
        return

    severity = st.radio("Gravité", ["Toutes", "CRITICAL", "MEDIUM", "LOW"], horizontal=True)
    data = graphql(ANOMALIES_QUERY, {"severity": None if severity == "Toutes" else severity, "limit": 200})
    anomalies = data.get("anomalies", [])
    if not anomalies:
        st.info("Aucune alerte pour l'instant. Elles apparaîtront ici dès que le détecteur ML (P3) "
                "en enregistrera — et en direct une fois l'étape 6 faite.")
        return

    df = pd.DataFrame([{
        # L'API renvoie l'heure en UTC ; on l'affiche à l'heure de Tunis.
        "Détectée le": pd.to_datetime(a["detectedAt"]).tz_convert("Africa/Tunis").tz_localize(None),
        "Gravité": a["severity"],
        "Type": a["anomalyType"],
        "Clinique": a["clinic"]["code"],
        "Gouvernorat": a["clinic"]["governorate"].replace("_", " "),
        "Médicament": a["medication"]["dciName"],
        "Z-score": round(a["zScore"], 2),
        "Jours restants": a["stockRunwayDays"],
        "Déficit prévu 24 h": a["forecastedDeficit24h"],
    } for a in anomalies])

    k1, k2, k3 = st.columns(3)
    k1.metric("Alertes", len(df))
    k2.metric("Critiques", int((df["Gravité"] == "CRITICAL").sum()))
    k3.metric("Cliniques touchées", df["Clinique"].nunique())

    # Chronologie : chaque point est une alerte, sa hauteur est le z-score (écart à la normale).
    fig = px.scatter(df, x="Détectée le", y="Z-score", color="Gravité", color_discrete_map=SEVERITY_COLORS,
                     hover_data=["Clinique", "Médicament", "Type", "Jours restants"], height=300)
    fig.add_hline(y=3, line_dash="dash", line_color=SEVERITY_COLORS["CRITICAL"], annotation_text="3σ")
    fig.update_layout(margin={"l": 0, "r": 0, "t": 10, "b": 0})
    st.plotly_chart(fig, width="stretch")
    st.dataframe(df, hide_index=True, width="stretch")


# =================================================================================
# PANNEAU 3 — INSPECTEUR DE L'AGENT IA (étape 5)
# =================================================================================
def _id_maps() -> tuple[dict, dict]:
    """Correspondances id -> libellé pour cliniques et médicaments (le REST renvoie des ids)."""
    clinics = api_get("/api/v1/clinics/")["results"]          # 12 cliniques < page de 50
    meds = api_get("/api/v1/medications/")["results"]
    return ({str(c["id"]): f"{c['code']} — {c['name']}" for c in clinics},
            {m["id"]: m["dci_name"] for m in meds})


def agent_panel(role: str) -> None:
    """Décisions de l'agent LangGraph (P4) : déclencheur, outils MCP, skills, recommandation, transfert.

    Métier : l'auditeur doit pouvoir CONTRÔLER pourquoi l'agent a proposé un transfert de
    médicaments (traçabilité de la décision IA). Données lues via REST /api/v1/agent-executions/.
    """
    st.subheader("🤖 Inspecteur de l'agent IA")
    if role not in AUDIT_ROLES:
        st.info("🔒 Les décisions de l'agent sont réservées aux auditeurs CNAM et à l'admin national.")
        return

    executions = api_get("/api/v1/agent-executions/")["results"]
    if not executions:
        st.info("Aucune exécution de l'agent pour l'instant. Elles apparaîtront ici quand l'agent "
                "LangGraph (P4, T19) sera branché : sur une alerte CRITICAL, une demande en darja "
                "ou l'audit horaire de Celery.")
        return

    clinic_names, med_names = _id_maps()
    labels = {e["id"]: f"{e['created_at'][:19].replace('T', ' ')} — {e['trigger_source']} — {e['thread_id']}"
              for e in executions}
    chosen = st.selectbox("Exécution (la plus récente d'abord)", list(labels), format_func=labels.get)
    e = next(x for x in executions if x["id"] == chosen)

    # Texte court (déclencheur, fil) en simple ligne ; seule la confiance est une « métrique » chiffrée.
    k1, k2 = st.columns([1, 2])
    k1.metric("Confiance de l'agent", f"{e['confidence_score']:.0%}")
    k2.markdown(f"**Déclencheur :** `{e['trigger_source']}`  \n**Fil (thread) :** `{e['thread_id']}`")

    st.markdown(f"**Recommandation :** {e['final_recommendation']}")
    if e.get("darja_transcript"):
        st.markdown(f"**Message reçu (darja) :** « {e['darja_transcript']} »")

    # Outils MCP : un tableau lisible (outil, arguments, résultat) au lieu d'un JSON replié.
    st.markdown("**Outils MCP appelés** (serveur CNAMQuotaMCP, P4)")
    tools = e["mcp_tools_invoked"] or []
    if tools:
        st.dataframe(pd.DataFrame([{
            "Outil": t.get("tool", str(t)) if isinstance(t, dict) else str(t),
            "Arguments": str(t.get("args", "")) if isinstance(t, dict) else "",
            "Résultat": str(t.get("result", "")) if isinstance(t, dict) else "",
        } for t in tools]), hide_index=True, width="stretch")
    else:
        st.caption("Aucun outil MCP appelé.")

    st.markdown("**Skills exécutés**")
    skills = e["skills_executed"] or []
    st.markdown("\n".join(f"- `{s}`" for s in skills) if skills else "_Aucun skill exécuté._")
    if e.get("parsed_intent_json"):
        with st.expander("Intention comprise (parsed intent)"):
            st.json(e["parsed_intent_json"])

    order = e.get("transfer_order")
    if order:
        st.markdown("**Ordre de transfert proposé**")
        st.write(f"🚚 {order['quantity']} × {med_names.get(order['medication'], order['medication'])} : "
                 f"{clinic_names.get(str(order['from_clinic']), order['from_clinic'])} → "
                 f"{clinic_names.get(str(order['to_clinic']), order['to_clinic'])} — statut **{order['status']}**")
        _approval_controls(role, order)
    else:
        st.caption("Pas d'ordre de transfert pour cette exécution.")

    if e.get("zk_receipt"):
        st.session_state["tx_to_verify"] = e["zk_receipt"]["tx_hash"]  # pré-remplit le vérificateur
        st.caption("Cette exécution a une preuve blockchain : elle est pré-remplie dans le vérificateur ci-dessous.")


def _approval_controls(role: str, order: dict) -> None:
    """L'agent ne fait que PROPOSER : seul l'admin national valide (ancrage on-chain) ou refuse."""
    if order["status"] != "PROPOSED":
        return
    if role != "NATIONAL_ADMIN":
        st.warning("⏳ En attente de validation par l'administrateur national.")
        return
    ok, no = st.columns(2)
    for col, verb, label in ((ok, "approve", "✅ Approuver et ancrer"), (no, "reject", "❌ Refuser")):
        if col.button(label, key=f"{verb}-{order['id']}", width="stretch"):
            with st.spinner("Décision transmise à l'agent…"):
                r = api_post(f"/api/v1/transfer-orders/{order['id']}/{verb}/")
            if r.status_code == 200:
                st.success(f"Ordre {r.json()['status']}.")
                st.rerun()
            else:
                st.error(r.json().get("detail", f"Erreur {r.status_code}"))


# =================================================================================
# PANNEAU 4 — VÉRIFICATEUR BLOCKCHAIN (étape 5)
# =================================================================================
# Adresse du nœud Anvil. Dans Docker : http://anvil-blockchain:8545 (docker-compose.yml).
WEB3_RPC_URL = os.environ.get("WEB3_RPC_URL", "http://localhost:8545")


def blockchain_panel(role: str) -> None:
    """Relit une transaction directement sur la blockchain Anvil à partir de son tx_hash.

    Métier : la preuve d'un transfert ne doit pas dépendre de notre base de données.
    N'importe quel contrôleur peut vérifier, sur la chaîne elle-même, que la transaction
    existe, qu'elle a réussi et dans quel bloc — sans qu'aucun diagnostic n'y figure.
    Liaisons : contracts/ (P2, T07-T08) écrit les transactions ; REST /api/v1/zk-receipts/
    garde la trace côté Django.
    """
    from web3 import Web3  # importé ici : seul ce panneau en a besoin

    st.subheader("⛓️ Vérificateur blockchain (Anvil)")
    w3 = Web3(Web3.HTTPProvider(WEB3_RPC_URL, request_kwargs={"timeout": 5}))
    try:
        latest = w3.eth.block_number
        chain_id = w3.eth.chain_id
    except Exception:
        st.error(f"Nœud blockchain injoignable ({WEB3_RPC_URL}). Le conteneur « anvil-blockchain » tourne-t-il ?")
        return
    c1, c2, c3 = st.columns(3)
    c1.metric("Réseau", "Anvil local" if chain_id == 31337 else f"chaîne {chain_id}")
    c2.metric("Chain ID", chain_id)
    c3.metric("Dernier bloc", latest)

    receipts = []
    if role in AUDIT_ROLES:
        receipts = api_get("/api/v1/zk-receipts/")["results"]
        if receipts:
            st.dataframe(pd.DataFrame([{
                "tx_hash": r["tx_hash"], "Bloc (base)": r["block_number"], "Réseau": r["network_name"],
                "Engagement ZK": r["zk_commitment_hash"][:18] + "…", "Vérifié on-chain": r["is_verified_on_chain"],
            } for r in receipts]), hide_index=True, width="stretch")
        else:
            st.caption("Aucun reçu enregistré pour l'instant (client Web3 de P2, T08). "
                       "Tu peux quand même vérifier n'importe quel tx_hash ci-dessous.")

    tx_hash = st.text_input("tx_hash à vérifier (0x…)", value=st.session_state.get("tx_to_verify", ""))
    if not st.button("Vérifier sur la blockchain") or not tx_hash:
        return
    try:
        receipt = w3.eth.get_transaction_receipt(tx_hash.strip())
    except Exception:
        st.error("❌ Transaction introuvable sur cette blockchain. Un tx_hash fabriqué (comme celui du "
                 "template d'origine) échoue ici : c'est tout l'intérêt de la vérification.")
        return

    ok = receipt["status"] == 1
    (st.success if ok else st.error)(
        f"{'✅ Transaction confirmée' if ok else '❌ Transaction échouée (revert)'} "
        f"dans le bloc {receipt['blockNumber']} ({latest - receipt['blockNumber']} blocs de confirmation).")
    st.json({
        "bloc": receipt["blockNumber"],
        "de": receipt["from"],
        "vers (contrat ou compte)": receipt["to"],
        "gaz utilisé": receipt["gasUsed"],
        "événements émis (logs)": len(receipt["logs"]),
    })
    known = next((r for r in receipts if r["tx_hash"].lower() == tx_hash.strip().lower()), None)
    if known:
        same_block = known["block_number"] == receipt["blockNumber"]
        (st.success if same_block else st.warning)(
            "Le bloc enregistré dans notre base correspond à la blockchain."
            if same_block else
            f"Attention : la base indique le bloc {known['block_number']}, la blockchain {receipt['blockNumber']}.")


# =================================================================================
# MISE À JOUR EN DIRECT — écoute de /events/ (étape 6, branchement du T02)
# =================================================================================
EVENT_LABELS = {"anomaly": "🚨 Nouvelle alerte", "agent": "🤖 Nouvelle décision de l'agent",
                "receipt": "⛓️ Nouvelle preuve blockchain"}


@st.cache_resource  # UN seul écouteur pour tout le serveur Streamlit, partagé par tous les onglets
# (recréé si ce fichier change : live_status() gère alors la remise à zéro du compteur)
def event_listener() -> dict:
    """Fil d'arrière-plan branché en permanence sur le flux SSE /events/ (events.py, T02).

    Il ne lit QUE le type et le numéro de l'objet (aucune donnée médicale, et pas besoin de
    token) ; il compte les événements reçus. Le détail est relu ensuite via GraphQL/REST,
    protégés par JWT. Si Django redémarre, il se reconnecte tout seul après 3 secondes.
    """
    from httpx_sse import connect_sse

    state = {"count": 0, "last": [], "connected": False, "lock": threading.Lock()}

    def run():
        while True:
            try:
                with httpx.Client(timeout=httpx.Timeout(5, read=None)) as client:
                    with connect_sse(client, "GET", f"{API_URL}/events/") as source:
                        state["connected"] = True
                        for sse in source.iter_sse():  # les « : ping » (commentaires) sont ignorés
                            if sse.event not in EVENT_LABELS:
                                continue
                            event = json.loads(sse.data)
                            with state["lock"]:
                                now = datetime.now(ZoneInfo("Africa/Tunis")).strftime("%H:%M:%S")  # heure de Tunis
                                state["last"].insert(0, {**event, "at": now})
                                del state["last"][10:]  # on garde les 10 derniers
                                state["count"] += 1
            except Exception:
                pass
            state["connected"] = False
            time.sleep(3)  # nouvelle tentative de connexion

    threading.Thread(target=run, daemon=True, name="medguard-sse").start()
    return state


@st.fragment(run_every=2)  # ce petit bloc se ré-exécute seul toutes les 2 s, sans recharger la page
def live_status() -> None:
    """Voyant « direct » + derniers événements ; recharge la page dès qu'un événement arrive."""
    listener = event_listener()
    seen = st.session_state.setdefault("seen_events", listener["count"])
    st.markdown("**📡 Direct** : " + ("🟢 connecté à /events/" if listener["connected"] else "🔴 reconnexion…"))
    with listener["lock"]:
        last = list(listener["last"])
    for ev in last[:5]:
        st.caption(f"{ev['at']} — {EVENT_LABELS[ev['type']]} n°{ev['id']}")
    if listener["count"] < seen:
        # L'écouteur a redémarré (code rechargé ou serveur relancé) : son compteur est reparti
        # de zéro. Ce n'est pas un nouvel événement -> on se resynchronise sans notifier.
        st.session_state["seen_events"] = listener["count"]
    elif listener["count"] > seen and last:
        st.session_state["seen_events"] = listener["count"]
        st.toast(f"{EVENT_LABELS[last[0]['type']]} (n°{last[0]['id']}) — tableau de bord mis à jour", icon="🔔")
        st.rerun(scope="app")  # relit toutes les données : carte, alertes, agent, blockchain


# =================================================================================
# DASHBOARD (après connexion)
# =================================================================================
# Une seule requête GraphQL (T01) alimente le résumé ET la carte.
SUMMARY_QUERY = """
{
  clinics {
    code name governorate
    stocks { quantityOnHand runwayDays medication { dciName } }
  }
}
"""


def dashboard_page() -> None:
    me = api_get("/api/auth/me/")  # qui suis-je ? (rôle, gouvernorat, clinique)

    with st.sidebar:
        st.subheader("👤 Connecté")
        st.write(f"**{me['username']}**")
        st.write(f"Rôle : `{me['role']}`")
        st.write(f"Gouvernorat : {me['governorate']}")
        if me.get("clinic_code"):
            st.write(f"Clinique : {me['clinic_code']}")
        st.button("Se déconnecter", on_click=logout)
        st.divider()
        live_status()

    st.title("💊 Tunihara-MedGuard — Centre de pilotage")

    data = graphql(SUMMARY_QUERY)
    clinics = data.get("clinics", [])
    c1, c2, c3 = st.columns(3)
    c1.metric("Cliniques CNAM", len(clinics))
    c2.metric("Gouvernorats couverts", len({c["governorate"] for c in clinics}))
    c3.metric("Stocks suivis", sum(len(c["stocks"]) for c in clinics))

    map_panel(clinics)
    st.divider()
    stocks_panel(clinics)
    st.divider()
    alerts_panel(me["role"])
    st.divider()
    agent_panel(me["role"])
    st.divider()
    blockchain_panel(me["role"])

    st.caption("Ce tableau de bord se met à jour tout seul dès qu'une alerte, une décision de l'agent "
               "ou une preuve blockchain est enregistrée (voyant 📡 Direct dans la barre latérale).")


# =================================================================================
# POINT D'ENTRÉE
# =================================================================================
if "token" not in st.session_state:
    login_page()
else:
    try:
        dashboard_page()
    except SessionExpired:
        st.session_state.pop("token", None)
        st.warning("Session expirée : reconnecte-toi.")
        login_page()
