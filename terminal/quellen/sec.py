"""SEC EDGAR (US-Börsenaufsicht): offizielle Unterlagen und Finanzzahlen börsenkotierter Firmen.

Die SEC verlangt, dass automatische Abfragen eine Kontaktangabe enthalten.
Trage dafür in .env (bzw. als GitHub-Secret) SEC_KONTAKT=deine@email.ch ein.
Ohne Kontaktangabe kann die SEC Anfragen ablehnen – das Terminal zeigt dann die
Prospektdaten aus anthropic.yaml und markiert fehlende Vergleichsdaten.
"""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

from ..cache import DatenFehler, hole

NAME = "SEC EDGAR"


def _kopf() -> dict:
    kontakt = os.getenv("SEC_KONTAKT", "").strip()
    return {"User-Agent": f"MarketTerminal/1.0 (private research{', ' + kontakt if kontakt else ''})"}


def _hole_json(url: str) -> dict:
    r = requests.get(url, headers=_kopf(), timeout=60)
    if r.status_code == 403:
        raise DatenFehler("SEC lehnt die Anfrage ab – bitte SEC_KONTAKT (E-Mail) in .env bzw. GitHub-Secrets eintragen")
    r.raise_for_status()
    return r.json()


def einreichungen(cik: str, anzahl: int = 12) -> list[dict]:
    """Neueste Unterlagen einer Firma (Prospekte, Nachträge, Mitteilungen) mit Link."""
    def laden():
        d = _hole_json(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json")["filings"]["recent"]
        liste = []
        for i in range(min(anzahl, len(d["form"]))):
            nr = d["accessionNumber"][i].replace("-", "")
            liste.append({"datum": d["filingDate"][i], "formular": d["form"][i],
                          "link": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{nr}/{d['primaryDocument'][i]}"})
        return liste

    return hole(f"sec_einreichungen_{cik}", NAME, 6, laden)[0]


def _cik_tabelle() -> dict:
    return hole("sec_tickers", NAME, 24 * 7, lambda: {
        v["ticker"]: v["cik_str"] for v in _hole_json("https://www.sec.gov/files/company_tickers.json").values()})[0]


def umsatz_und_aktien(ticker: str, cik: int | None = None) -> dict:
    """Umsatz der letzten 12 Monate (Summe der 4 letzten Quartale), Wachstum zum Vorjahr
    und verwässerte Aktienanzahl – aus den XBRL-Finanzdaten der Quartals- und Jahresberichte."""
    def laden():
        nummer = cik or _cik_tabelle().get(ticker)
        if not nummer:
            raise DatenFehler(f"{ticker} nicht im SEC-Verzeichnis")
        roh = _hole_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(nummer):010d}.json")
        fakten = roh["facts"]["us-gaap"]
        quartale = {}
        for feld in ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"):
            for x in fakten.get(feld, {}).get("units", {}).get("USD", []):
                if not x.get("start"):
                    continue
                tage = (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days
                if 80 <= tage <= 100:  # nur echte 3-Monats-Werte
                    quartale[x["end"]] = max(quartale.get(x["end"], 0), x["val"])
        enden = sorted(quartale)
        if len(enden) < 8:
            raise DatenFehler(f"Zu wenige Quartalsumsätze für {ticker}")
        ttm = sum(quartale[e] for e in enden[-4:])
        vorjahr = sum(quartale[e] for e in enden[-8:-4])
        aktien = [x for x in fakten.get("WeightedAverageNumberOfDilutedSharesOutstanding", {}).get("units", {}).get("shares", [])
                  if x.get("start") and 80 <= (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days <= 100]
        aktien.sort(key=lambda x: (x["end"], x.get("filed", "")))
        if not aktien:
            raise DatenFehler(f"Keine Aktienanzahl für {ticker}")
        return {"firma": roh.get("entityName"), "umsatz_ttm": ttm, "wachstum": (ttm / vorjahr - 1) * 100 if vorjahr else None,
                "aktien": aktien[-1]["val"], "stand": enden[-1]}

    return hole(f"sec_fakten_{ticker}", NAME, 24, laden)[0]


UMSATZ_FELDER = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                 "RevenueFromContractWithCustomerIncludingAssessedTax")


def geschaeftszahlen(cik: int) -> dict:
    """Jahreswerte (Umsatz, operativer Gewinn, Reingewinn), die letzten 12 Monate und die Aktienanzahl.

    Letzte 12 Monate = letztes Geschäftsjahr + laufendes Jahr bis heute - gleicher Zeitraum im Vorjahr.
    (Das 4. Quartal wird in den Berichten meist nicht einzeln ausgewiesen.)
    """
    def laden():
        roh = _hole_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json")
        gaap = roh["facts"]["us-gaap"]

        def zeitraeume(felder):
            werte = {}                               # (Ende, Tage) -> (eingereicht, Wert); neuste Einreichung zählt
            for feld in felder:
                for x in gaap.get(feld, {}).get("units", {}).get("USD", []):
                    if x.get("start"):
                        k = (x["end"], (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days)
                        neu = (x.get("filed", ""), x["val"])
                        werte[k] = max(werte.get(k, neu), neu)
            return {k: v[1] for k, v in werte.items()}

        jahre, ttm, stand = {}, {}, None
        for name, felder in (("umsatz", UMSATZ_FELDER), ("operativ", ("OperatingIncomeLoss",)), ("gewinn", ("NetIncomeLoss",))):
            z = zeitraeume(felder)
            voll = {e: v for (e, t), v in z.items() if 350 <= t <= 380}
            if not voll:
                raise DatenFehler(f"Keine Jahreswerte für {name} (CIK {cik})")
            for e, v in voll.items():
                jahre.setdefault(e, {})[name] = v
            fj = max(voll)
            laufend = [(e, t) for e, t in z if e > fj and t < 300
                       and abs((date.fromisoformat(e) - date.fromisoformat(fj)).days - t) <= 10]
            ttm[name], stand = voll[fj], fj
            if laufend:
                e, t = max(laufend)
                vor = [v for (e2, t2), v in z.items() if abs(t2 - t) <= 10
                       and abs((date.fromisoformat(e) - date.fromisoformat(e2)).days - 365) <= 12]
                if not vor:
                    raise DatenFehler(f"Vorjahreszeitraum für {name} fehlt (CIK {cik})")
                ttm[name], stand = voll[fj] + z[(e, t)] - vor[0], e
        aktien = roh["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"]
        return {"jahre": dict(sorted(jahre.items())), "ttm": ttm, "stand": stand,
                "aktien": max(aktien, key=lambda x: (x["end"], x["filed"]))["val"]}

    return hole(f"sec_geschaeftszahlen_{cik}", NAME, 24, laden)[0]


def firmenpanel(ab: int = 2009, min_umsatz: float = 1e9) -> dict:
    """Jahresumsatz und operativer Gewinn aller bei der SEC berichtenden Firmen, auch der seither verschwundenen.

    {cik: {"name": ..., "jahre": {"2019": [umsatz, operativer Gewinn oder None]}}}
    Nur Firmen, die mindestens einmal `min_umsatz` erreicht haben.
    """
    bis = date.today().year - 1                      # letztes Jahr, für das fast alle Berichte vorliegen

    def eine(auftrag):
        jahr, feld = auftrag
        r = requests.get(f"https://data.sec.gov/api/xbrl/frames/us-gaap/{feld}/USD/CY{jahr}.json", headers=_kopf(), timeout=60)
        if r.status_code == 404:                     # Feld gab es in diesem Jahr nicht
            return jahr, feld, []
        r.raise_for_status()
        return jahr, feld, r.json()["data"]

    def laden():
        auftraege = [(j, f) for j in range(ab, bis + 1) for f in UMSATZ_FELDER + ("OperatingIncomeLoss",)]
        firmen = {}
        with ThreadPoolExecutor(3) as pool:          # 3 gleichzeitig: unter dem SEC-Limit von 10 pro Sekunde
            for jahr, feld, daten in pool.map(eine, auftraege):
                for x in daten:
                    f = firmen.setdefault(str(x["cik"]), {"name": x["entityName"], "jahre": {}})
                    w = f["jahre"].setdefault(str(jahr), [0, None])
                    if feld == "OperatingIncomeLoss":
                        w[1] = x["val"]
                    else:
                        w[0] = max(w[0], x["val"])
        return {c: f for c, f in firmen.items() if max(w[0] for w in f["jahre"].values()) >= min_umsatz}

    return hole(f"sec_firmenpanel_{bis}", NAME, 24 * 30, laden)[0]
