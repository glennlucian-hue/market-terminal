"""Seite "Outside View" (Einstellungen in aussensicht.yaml).

Zwei Fragen, bewusst getrennt:
  1. Was muss passieren, damit der heutige Kurs aufgeht? (umgekehrte Bewertungsrechnung)
  2. Wie oft ist das vergleichbaren Firmen gelungen? (alle US-Firmen seit 2009, auch verschwundene)
"""
import statistics
from datetime import date

import plotly.graph_objects as go
import yaml

from . import charts
from .konfiguration import PROJEKT
from .quellen import sec, yahoo

QUELLE = "SEC EDGAR; eigene Berechnung"
JAHRE = 5


def konfig() -> dict | None:
    pfad = PROJEKT / "aussensicht.yaml"
    return yaml.safe_load(pfad.read_text(encoding="utf-8")) if pfad.exists() else None


# --- Bewertung ---------------------------------------------------------------------------
def wert(umsatz, wachstum, marge_heute, marge_ziel, zins, ewig, jahre=JAHRE) -> float:
    """Barwert der Gewinne: Umsatz wächst `jahre` lang, die Nettomarge läuft gleichmässig auf das Ziel zu."""
    summe = gewinn = 0.0
    for t in range(1, jahre + 1):
        marge = marge_heute + (marge_ziel - marge_heute) * t / jahre
        gewinn = umsatz * (1 + wachstum) ** t * marge
        summe += gewinn / (1 + zins) ** t
    return summe + gewinn * (1 + ewig) / (zins - ewig) / (1 + zins) ** jahre


def noetiges_wachstum(boersenwert, *args) -> float | None:
    """Umsatzwachstum pro Jahr, bei dem `wert` genau den Börsenwert ergibt (None = ausserhalb -60 % bis +200 %)."""
    umsatz, marge_heute, marge_ziel, zins, ewig = args
    f = lambda g: wert(umsatz, g, marge_heute, marge_ziel, zins, ewig) - boersenwert
    a, b = -0.6, 2.0
    if marge_ziel <= 0 or f(a) > 0 or f(b) < 0:
        return None
    for _ in range(60):
        m = (a + b) / 2
        a, b = (m, b) if f(m) < 0 else (a, m)
    return (a + b) / 2


# --- Vergleichsfirmen ----------------------------------------------------------------------
def bereinige(panel: dict) -> dict:
    """{cik: {jahr: (umsatz, operative Marge oder None)}} ohne Doppelzählungen und offensichtliche Tippfehler."""
    gesehen, sauber = set(), {}
    for cik, f in panel.items():
        roh = {int(j): w for j, w in f["jahre"].items() if w[0] > 0}
        reihe = {}
        for j, (u, op) in roh.items():
            nachbarn = [roh[k][0] for k in (j - 1, j + 1) if k in roh]
            if nachbarn and all(u > 8 * n or u < n / 8 for n in nachbarn):
                continue                             # Einheitenfehler in der Einreichung
            if (j, u) in gesehen:
                continue                             # Tochterfirma meldet dieselben Zahlen wie die Mutter
            gesehen.add((j, u))
            reihe[j] = (u, op / u if op is not None and abs(op) <= u else None)
        if reihe:
            sauber[cik] = reihe
    return sauber


def quantil(werte: list, q: float) -> float:
    s = sorted(werte)
    p = q * (len(s) - 1)
    i = int(p)
    return s[i] + (s[min(i + 1, len(s) - 1)] - s[i]) * (p - i)


def spaeteres_wachstum(p: dict, faelle: list, h: int, bis: int) -> dict:
    """Umsatzwachstum pro Jahr über die nächsten h Jahre. Fälle ohne spätere Zahl werden separat gezählt."""
    moeglich = [(c, j) for c, j in faelle if j + h <= bis]
    g = [(p[c][j + h][0] / p[c][j][0]) ** (1 / h) - 1 for c, j in moeglich if j + h in p[c]]
    return {"werte": g, "faelle": len(g), "firmen": len({c for c, j in moeglich if j + h in p[c]}),
            "verschwunden": len(moeglich) - len(g), "q": {q: quantil(g, q / 100) for q in (10, 25, 50, 75, 90)} if g else {}}


def _firma(f: dict, cfg: dict, panel: dict, namen: dict, bis: int) -> dict:
    z = sec.geschaeftszahlen(f["cik"])
    kurs, _ = yahoo.kurse(f["ticker"])
    preis, ttm = float(kurs.iloc[-1]), z["ttm"]
    umsatz, marge, op_marge = ttm["umsatz"], ttm["gewinn"] / ttm["umsatz"], ttm["operativ"] / ttm["umsatz"]
    boersenwert = preis * z["aktien"]
    zins, ewig = cfg["diskontsatz"] / 100, cfg["ewiges_wachstum"] / 100
    p = {c: r for c, r in panel.items() if c != str(f["cik"])}

    gross = [(c, j) for c, r in p.items() for j, (u, _) in r.items() if umsatz / 3 <= u <= umsatz * 3]
    sprung = [(c, j) for c, r in p.items() for j, (u, _) in r.items()
              if u >= 5e9 and j - 1 in r and r[j - 1][0] >= 1e9 and u >= 1.8 * r[j - 1][0]]
    basis = spaeteres_wachstum(p, gross, JAHRE, bis)

    # Eigene Margen der letzten 10 abgeschlossenen Geschäftsjahre vor dem aktuellen
    eigene = [(e, w) for e, w in z["jahre"].items() if {"umsatz", "gewinn", "operativ"} <= w.keys()]
    frueher = [w["gewinn"] / w["umsatz"] for _, w in eigene[:-1]][-10:]
    szenarien = [("Marge bleibt wie heute", marge),
                 ("Marge fällt auf das frühere Hoch", max(frueher)),
                 ("Marge fällt auf den 10-Jahres-Median", statistics.median(frueher))]
    zeilen = []
    for name, m in szenarien:
        g = [noetiges_wachstum(boersenwert, umsatz, marge, m, zins + d, ewig) for d in (-0.02, 0, 0.02)]
        geschafft = sum(1 for x in basis["werte"] if x >= g[1]) if g[1] is not None else None
        zeilen.append({"name": name, "marge": m, "g": g, "geschafft": geschafft, "von": basis["faelle"]})

    # Hohe operative Marge: pro Firma zählt nur das erste Jahr, sonst dominieren Dauer-Gewinner wie Visa
    schwelle, hoch = 0.40, []
    for c, r in p.items():
        erste = next((j for j in sorted(r) if r[j][0] >= 5e9 and r[j][1] is not None and r[j][1] >= schwelle), None)
        if erste and erste + 3 <= bis:
            spaeter = r.get(erste + 3, (None, None))[1]
            hoch.append({"name": namen[c], "jahr": erste, "start": r[erste][1], "spaeter": spaeter})
    mit = [h for h in hoch if h["spaeter"] is not None]
    margen = {"schwelle": schwelle, "faelle": len(mit), "ohne": len(hoch) - len(mit),
              "start": statistics.median(h["start"] for h in mit), "spaeter": statistics.median(h["spaeter"] for h in mit),
              "gehalten": sum(h["spaeter"] >= schwelle for h in mit),
              "halbiert": sum(h["spaeter"] < h["start"] / 2 for h in mit),
              "liste": sorted(mit, key=lambda h: h["spaeter"] - h["start"])}

    return {**f, "ok": True, "preis": preis, "kurs_stand": kurs.index[-1], "stand": date.fromisoformat(z["stand"]),
            "umsatz": umsatz, "gewinn": ttm["gewinn"], "marge": marge, "op_marge": op_marge, "boersenwert": boersenwert,
            "kgv": boersenwert / ttm["gewinn"] if ttm["gewinn"] > 0 else None,
            "dauergewinn": boersenwert * (zins - ewig) / (1 + ewig), "zeilen": zeilen, "basis": basis,
            "sprung3": spaeteres_wachstum(p, sprung, 3, bis), "margen": margen,
            "chart_umsatz": _faecher(f["name"], eigene, umsatz, z["stand"], basis, zeilen),
            "chart_marge": charts.balken(
                [e[:4] for e, _ in eigene] + ["12 Mt."], [w["operativ"] / w["umsatz"] * 100 for _, w in eigene] + [op_marge * 100],
                titel=f"{f['name']}: operative Marge je Geschäftsjahr", untertitel="in % des Umsatzes; rechts die letzten 12 Monate",
                quelle=QUELLE, breit=True, beschriftung=[f"{w['operativ'] / w['umsatz'] * 100:.0f}%" for _, w in eigene] + [f"{op_marge * 100:.0f}%"])}


def _faecher(name, eigene, umsatz, stand, basis, zeilen):
    """Umsatz bisher und der Bereich, in dem ähnlich grosse Firmen 5 Jahre später lagen."""
    start = int(stand[:4]) + (int(stand[5:7]) - 1) / 12
    x = [start + i for i in range(JAHRE + 1)]
    pfad = lambda g: [umsatz / 1e9 * (1 + g) ** i for i in range(JAHRE + 1)]
    fig = go.Figure()
    for u, o, farbe, text in ((10, 90, "rgba(42,150,212,0.18)", "mittlere 80 %"), (25, 75, "rgba(42,150,212,0.38)", "mittlere 50 %")):
        fig.add_trace(go.Scatter(x=x + x[::-1], y=pfad(basis["q"][o]) + pfad(basis["q"][u])[::-1], fill="toself", mode="lines",
                                 fillcolor=farbe, line=dict(width=0), name=text, hoverinfo="skip"))
    for z, farbe in zip(zeilen, (charts.FARBEN[4], charts.FARBEN[0], charts.FARBEN[2])):
        if z["g"][1] is not None:
            fig.add_trace(go.Scatter(x=x, y=pfad(z["g"][1]), mode="lines", line=dict(color=farbe, width=2, dash="dash"),
                                     name=f"nötig bei {z['marge'] * 100:.0f} % Marge", hovertemplate="%{y:,.0f} Mrd."))
    fig.add_trace(go.Scatter(x=[int(e[:4]) + (int(e[5:7]) - 1) / 12 for e, _ in eigene] + [start],
                             y=[w["umsatz"] / 1e9 for _, w in eigene] + [umsatz / 1e9], mode="lines",
                             line=dict(color=charts.TINTE, width=2), name="Umsatz bisher", hovertemplate="%{y:,.1f} Mrd."))
    fig.update_layout(height=340, margin=dict(l=4, r=56, t=28, b=28), paper_bgcolor=charts.HINTERGRUND,
                      plot_bgcolor=charts.HINTERGRUND, font=dict(family=charts.SCHRIFT, size=11, color=charts.GRAU),
                      legend=dict(orientation="h", x=0, y=1.02, yanchor="bottom", font=dict(color=charts.TINTE)),
                      xaxis=dict(showgrid=False, linecolor=charts.ACHSE, showline=True, tickformat="d"),
                      yaxis=dict(side="right", type="log", gridcolor=charts.RASTER, tickvals=[5, 10, 20, 50, 100, 200, 500, 1000, 2000]))
    return charts.figur(f"{name}: Umsatz bisher und was der Kurs verlangt",
                        "Mrd. USD, logarithmische Skala; blau = wo ähnlich grosse Firmen nach 5 Jahren lagen", QUELLE,
                        charts._html(fig, f"chart{next(charts._zaehler)}"), breit=True)


def baue(d) -> dict:
    cfg = konfig()
    if not cfg:
        return {}
    roh = sec.firmenpanel()
    panel, bis = bereinige(roh), date.today().year - 1
    firmen = []
    for f in cfg["firmen"]:
        try:
            firmen.append(_firma(f, cfg, panel, {c: x["name"] for c, x in roh.items()}, bis))
        except Exception as e:
            d.fehler[f"aussensicht_{f['ticker']}"] = f"{type(e).__name__}: {e}"
            firmen.append({**f, "ok": False, "fehler": str(e)})
    return {"cfg": cfg, "firmen": firmen, "anzahl": len(panel), "bis": bis}
