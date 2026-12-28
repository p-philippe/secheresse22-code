"""Construit la base et la page d'un département à partir des bases ouvertes.

Côtes-d'Armor : donnees/eau22.sqlite et site/. Autre département, le 35 par exemple : donnees/eau35.sqlite et sites/35/.

    python pipeline/construire.py            # réutilise le cache
    python pipeline/construire.py --maj      # retélécharge les données récentes
    python pipeline/construire.py --maj --departement 35
"""
import argparse
import json
import re
import shutil
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing

import numpy as np
import pandas as pd

import indicateurs as ind
import nappes as modele
import sources
import territoire

SCHEMA = """
CREATE TABLE lieux (couche TEXT, lieu TEXT, nom TEXT, lon REAL, lat REAL, PRIMARY KEY (couche, lieu));
CREATE TABLE mesures (couche TEXT, lieu TEXT, periode TEXT, valeur REAL, normale REAL, classe INTEGER, PRIMARY KEY (couche, lieu, periode));
CREATE TABLE journalier (couche TEXT, lieu TEXT, jour TEXT, valeur REAL, habituel REAL, PRIMARY KEY (couche, lieu, jour));
CREATE TABLE seuils (lieu TEXT, ans INTEGER, m3s REAL, jours_dessous INTEGER, PRIMARY KEY (lieu, ans));
CREATE TABLE communes (code TEXT PRIMARY KEY, nom TEXT, population INTEGER, maille INTEGER, pluie_prevue_mm REAL,
    restriction_potable INTEGER, restriction_rivieres INTEGER, restriction_nappes INTEGER);
CREATE TABLE nappes_3_mois (nappe TEXT, pluie TEXT, jour TEXT, niveau REAL, risque_basse INTEGER, PRIMARY KEY (nappe, pluie, jour));
CREATE TABLE pluies_3_mois (pluie TEXT PRIMARY KEY, probabilite INTEGER);
CREATE TABLE nappes_pluie_minimale (nappe TEXT PRIMARY KEY, mm INTEGER, pourcent_normale REAL, annees_atteintes INTEGER, annees INTEGER);
CREATE TABLE nappes_essais (nappe TEXT, annee INTEGER, risque_annonce REAL, basse INTEGER, ecart_m REAL, dans_fourchette INTEGER);
CREATE TABLE previsions (commune TEXT, debut TEXT, mm REAL, PRIMARY KEY (commune, debut));
"""


def xy(lon, lat):
    t = territoire.ici
    return (lon - t.ouest) * t.echelle, (t.nord - lat) * t.echelle * t.etirement


def trace(lignes, pas=1.0, ferme=True):
    """Chemin SVG arrondi au pas : deux communes voisines gardent la même frontière."""
    d = []
    for ligne in lignes:
        points = []
        for p in ligne:
            q = tuple(round(round(v / pas) * pas, 1) for v in xy(p[0], p[1]))
            if not points or q != points[-1]:
                points.append(q)
        if len(points) > (3 if ferme else 1):
            d.append("M" + "L".join(f"{x:g} {y:g}" for x, y in points) + ("Z" if ferme else ""))
    return "".join(d)


def anneaux(g):
    return [a for p in (g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]) for a in p]


def lignes(g):
    return g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]


def longueur_km(g):
    return sum(float(np.hypot(np.diff(a[:, 0]) * 111.3 / territoire.ici.etirement, np.diff(a[:, 1]) * 111.3).sum()) for a in (np.array(l)[:, :2] for l in lignes(g)))


def point(lon, lat, **reste):
    x, y = xy(lon, lat)
    return {"x": round(x, 1), "y": round(y, 1), **reste}


def proche(t, lon, lat):
    """Numéro du point de grille le plus proche."""
    return int(((t["lon"] - lon) ** 2 / territoire.ici.etirement ** 2 + (t["lat"] - lat) ** 2).to_numpy().argmin())


def bloc_communes(collecte):
    grille, prev = collecte["mailles"]["mailles"], collecte["prevision"]["grille"]
    sortie = []
    for c in collecte["communes"]:
        lon, lat = c["centre"]["coordinates"]
        sortie.append(point(lon, lat, c=c["code"], n=c["nom"], h=c.get("population") or 0, d=trace(anneaux(c["contour"]), 0.4),
                            m=proche(grille, lon, lat), p=round(float(prev["mm"].iloc[proche(prev, lon, lat)]), 1), g=proche(prev, lon, lat),
                            r=ind.restrictions(collecte["restrictions"].get(c["code"], {}))))
    return sortie


def sans_normale(serie, libelle):
    """Sous un barrage, le débit dépend des lâchers : la mesure reste, sans classement (même règle que la DREAL Bretagne)."""
    if not re.search("aval (barrage|retenue)", libelle):
        return serie
    return serie | {c: [None] * len(serie[c]) for c in "mkqb" if c in serie} | {"r": 1, "a": serie["a"] | {"z": [], "s": []}}


def bloc_avenir(niveau, mois, recent, premier_mois, date):
    """Prévision à trois mois d'une nappe, essais sur les années passées, et part de chaque pluie."""
    m = mois.set_index(pd.PeriodIndex(mois["DATE"].astype(str), freq="M")).sort_index()
    r = recent.set_index(pd.to_datetime(recent["DATE"].astype(str))).sort_index()
    nappe = modele.Nappe(niveau, modele.complete(m["PRETOTM"], r["PRENEI"] + r["PRELIQ"]), modele.complete(m["ETP"], r["ETP"]), date)
    prevu = modele.prevoit(nappe)
    if prevu is None:
        return None, [], None
    essais = modele.essais(nappe)
    prevu["t"] = modele.pluie_passee(nappe, ind.pluie_par_jour(premier_mois))
    return (prevu | ({"m": round(float(np.median([e[3] for e in essais])), 2)} if essais else {}), essais,
            modele.parts_des_pluies(nappe))


def bilan_essais(nappes):
    """Essais de toutes les nappes, rangés selon les trois états de la carte (normale, incertaine, basse) : [essais, nappes vraiment basses]."""
    e = [x for p in nappes for x in p["essais"]]
    rang = np.searchsorted((1 - modele.SUR, modele.SUR), [x[1] for x in e], side="right")
    return {"n": [[int((rang == k).sum()), sum(x[2] for x, r in zip(e, rang) if r == k)] for k in range(3)],
            "f": sum(x[4] for x in e)}


def bilan_pluies(nappes):
    """Probabilité (%) d'une pluie faible, normale ou forte dans les trois mois : la même pour toutes les nappes."""
    parts = [p["parts"] for p in nappes if p["parts"] is not None]
    return modele.probabilites(np.mean(parts, 0)) if parts else None


def dernier_jour(debits, date):
    """Dernier jour mesuré par au moins la moitié des stations, sans attendre la pluie ; jamais avant la date commune."""
    jours = pd.Series([x.index[-1] for x in debits if len(x) and (date - x.index[-1]).days <= 20])
    return max(date, jours.quantile(0.5, interpolation="lower")) if len(jours) else date


def bloc_stations(collecte, mois, date, date_rivieres):
    grille = collecte["mailles"]["mailles"]
    rivieres, nappes, avenir = [], [], []
    vues = set()
    for s in collecte["stations_hydro"]:
        site, x = s["code_site"], collecte.get(f"hydro_{s['code_site']}")
        if site in vues or x is None or not len(x) or (date - x.index[-1]).days > 20:
            continue
        vues.add(site)
        nom = re.sub(r" \[.*?\]", "", s["libelle_site"])
        serie = ind.serie_station(x, date, 3, date_rivieres) | {"a": ind.annee(x[:date_rivieres], ind.periodes(date)[0].start_time, collecte["seuils"].get(site, {}), 3)}
        rivieres.append(point(s["longitude_station"], s["latitude_station"], c=site, n=nom, **sans_normale(serie, s["libelle_station"])))
    for p in collecte["piezometres"]:
        x = collecte[f"nappe_{p['code_bss'].replace('/', '_')}"]
        lon, lat = p["geometry"]["coordinates"] if p.get("geometry") else (p["x"], p["y"])
        niveau = x["niveau"][x["niveau"] > 0]
        if niveau[:date].empty:
            continue
        nappes.append(point(lon, lat, c=p["code_bss"], n=p["nom_commune"], **ind.serie_station(niveau, date, 2)))
        maille = grille.iloc[proche(grille, lon, lat)]
        ici = lambda t: t[(t["LAMBX"] == maille["LAMBX"]) & (t["LAMBY"] == maille["LAMBY"])]
        avenir.append((niveau, ici(mois), ici(collecte["ciel_recent"]), ici(collecte["pluie_3_mois"]), date))
        passe = ind.meme_saison(niveau.asfreq("D"), niveau.index[-1])
        if nappes[-1]["k"][-1] is not None and niveau.iloc[-1] < passe.min():
            nappes[-1]["z"] = int(passe.index[0].year)
        if x["profondeur"].notna().any():
            nappes[-1]["o"] = round(float(x["profondeur"].dropna().iloc[-1]), 2)
    with ProcessPoolExecutor() as pool:  # une nappe par processeur
        for nappe, (prevu, essais, parts) in zip(nappes, pool.map(bloc_avenir, *zip(*avenir))):
            nappe["e"], nappe["essais"], nappe["parts"] = prevu, essais, parts
    utiles = lambda l: [s for s in l if "r" in s or any(c is not None for c in s["k"])]
    return utiles(rivieres), utiles(nappes)


def bloc_petits(collecte):
    etats = {"Ecoulement visible acceptable": 0, "Ecoulement visible": 0, "Ecoulement visible faible": 1, "Ecoulement non visible": 2, "Assec": 3}
    o = collecte["petits_cours_eau"]
    derniere = pd.to_datetime(o["date_observation"])
    o = o[(derniere.max() - derniere).dt.days <= 40]
    return str(derniere.max().date()), [point(r.longitude, r.latitude, n=f"{r.libelle_station} à {r.libelle_commune.title()}", e=etats[r.libelle_ecoulement])
                                        for r in o.itertuples() if r.libelle_ecoulement in etats]


def calculer(collecte):
    recent = collecte["ciel_recent"]
    date = pd.Timestamp(str(recent["DATE"].max()))
    mois = pd.concat(v for n, v in collecte.items() if n.startswith("mois_"))
    prevu = ind.tranches(collecte["prevision"]["heures"], collecte["prevision"]["depart"])
    communes = bloc_communes(collecte)
    date_rivieres = dernier_jour([x for n, x in collecte.items() if n.startswith("hydro_")], date)
    rivieres, nappes = bloc_stations(collecte, mois, date, date_rivieres)
    date_petits, petits = bloc_petits(collecte)
    eaux = [f for f in collecte["cours_eau"] if f["geometry"] and f["properties"]["TopoOH"] and longueur_km(f["geometry"]) >= 18]
    d = {"date": str(date.date()), "sim2": str(pd.Timestamp(collecte["sim2"]).date()), "date_rivieres": str(date_rivieres.date()), "periodes": [str(p) for p in ind.periodes(date)] + ["30j", "jour"], "communes": communes,
         "mailles": ind.ciel(mois, recent, collecte["pluie_jours"], collecte["mailles"]["mailles"], date),
         "rivieres": rivieres, "nappes": nappes, "essais": bilan_essais(nappes), "chances": bilan_pluies(nappes),
         "petits": petits, "date_petits": date_petits,
         "prevision": collecte["prevision"]["depart"],
         "tranches": [t.strftime("%Y-%m-%dT%H") for t in prevu.columns],
         "voisins": "".join(trace(anneaux(f["geometry"]), 1.5) for f in collecte["voisins"]),
         "eaux": "".join(trace(lignes(f["geometry"]), 1.5, False) for f in eaux)}
    utiles = sorted({c["g"] for c in communes})
    d["pluies"] = [[round(float(v), 1) for v in prevu.iloc[i]] for i in utiles]
    for c in communes:
        c["g"] = utiles.index(c["g"])
    return d


def lonlat(p):
    t = territoire.ici
    return t.ouest + p["x"] / t.echelle, t.nord - p["y"] / t.echelle / t.etirement


def ecrire_base(d, grille):
    chemin = territoire.ici.base
    chemin.parent.mkdir(exist_ok=True)
    chemin.unlink(missing_ok=True)
    lieux, mesures = [], []
    series = [(c, str(i), f"maille {i}", grille["lon"][i], grille["lat"][i], s) for c, l in d["mailles"].items() for i, s in enumerate(l)]
    series += [(c, p["c"], p["n"], *lonlat(p), p) for c in ("rivieres", "nappes") for p in d[c]]
    for couche, lieu, nom, lon, lat, s in series:
        lieux.append((couche, lieu, nom, round(float(lon), 5), round(float(lat), 5)))
        # Le cumul sur douze mois va jusqu'au dernier jour, et non sur trente jours.
        mesures += [(couche, lieu, "jour" if (couche, p) == ("cumul", "30j") else p, *v) for p, *v in zip(d["periodes"], s["v"], s["m"], s["k"]) if v[0] is not None]
    jours = [(c, p["c"], str(j.date()), v, h) for c in ("rivieres", "nappes") for p in d[c] if "j" in p
             for j, v, h in zip(pd.date_range(end=p["dj"], periods=len(p["j"])), p["j"], p["b"]) if v is not None]
    with closing(sqlite3.connect(chemin)) as base, base:
        base.executescript(SCHEMA)
        base.executemany("INSERT INTO lieux VALUES (?,?,?,?,?)", lieux)
        base.executemany("INSERT INTO mesures VALUES (?,?,?,?,?,?)", mesures)
        base.executemany("INSERT INTO journalier VALUES (?,?,?,?,?)", jours)
        base.executemany("INSERT INTO seuils VALUES (?,?,?,?)", [(p["c"], *s) for p in d["rivieres"] for s in p["a"]["s"]])
        base.executemany("INSERT INTO communes VALUES (?,?,?,?,?,?,?,?)", [(c["c"], c["n"], c["h"], c["m"], c["p"], *c["r"]) for c in d["communes"]])
        base.executemany("INSERT INTO nappes_3_mois VALUES (?,?,?,?,?)", [
            (p["c"], pluie, str((pd.Timestamp(p["e"]["d"]) + pd.Timedelta(days=int(j))).date()), v, risque if j == modele.JOURS else None)
            for p in d["nappes"] if p["e"] for pluie, (risque, niveaux) in zip(("faible", "normale", "forte"), p["e"]["s"]) for j, v in zip(modele.PAS, niveaux)])
        base.executemany("INSERT INTO pluies_3_mois VALUES (?,?)", zip(("faible", "normale", "forte"), d["chances"] or []))
        base.executemany("INSERT INTO nappes_pluie_minimale VALUES (?,?,?,?,?)", [(p["c"], *(p["e"]["r"] or [None] * 4)) for p in d["nappes"] if p["e"]])
        base.executemany("INSERT INTO nappes_essais VALUES (?,?,?,?,?,?)", [
            (p["c"], a, round(r, 2), int(b), round(e, 2), int(f)) for p in d["nappes"] for a, r, b, e, f in p["essais"]])
        base.executemany("INSERT INTO previsions VALUES (?,?,?)", [(c["c"], t, v) for c in d["communes"] for t, v in zip(d["tranches"], d["pluies"][c["g"]])])
    return len(mesures)


# Propres à eau22.vercel.app : la copie d'un autre département a son éditeur et son hébergeur, à indiquer par lui.
MENTIONS = ("<h3>Mentions légales</h3><p>Ce site est édité à titre non professionnel par un particulier, qui a choisi de rester anonyme comme la loi le permet. "
            "Hébergeur : Vercel Inc., 440 N Barranca Avenue #4133, Covina, CA 91723, États-Unis. Pour toute remarque : bouton « Votre avis ».</p>")


def ecrire_page(texte):
    """Remplit le modèle web/page.html ; un autre département reçoit aussi les icônes et les réglages du site."""
    ici, modele_page = territoire.ici, (territoire.RACINE / "web" / "page.html").read_text(encoding="utf-8")
    sortie = modele_page.replace("__NUMERO__", ici.code).replace("__NOM__", ici.nom)
    sortie = sortie.replace("__MENTIONS__", MENTIONS if ici.code == "22" else "")
    sortie = sortie.replace("/*DONNEES*/null", texte.replace("</", "<\\/"))
    ici.site.mkdir(parents=True, exist_ok=True)
    (ici.site / "index.html").write_text(sortie, encoding="utf-8")
    if ici.code != "22":
        for fichier in ("favicon.ico", "favicon.svg", "apple-touch-icon.png", "vercel.json"):
            shutil.copy(territoire.RACINE / "site" / fichier, ici.site)
    return len(sortie)


def main():
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--maj", action="store_true", help="retélécharge les données récentes")
    options.add_argument("--departement", default="22", help="numéro du département de métropole (22 par défaut)")
    choix = options.parse_args()
    try:
        ici = territoire.choisir(choix.departement)
    except ValueError as e:
        options.error(str(e))
    collecte = sources.tout_collecter(choix.maj)
    ici.nom = collecte["nom"]
    d = calculer(collecte)
    print(f"Base : {ecrire_base(d, collecte['mailles']['mailles'])} mesures")
    for p in d["nappes"]:
        del p["essais"], p["parts"]  # la page n'en montre que le bilan
    texte = json.dumps(d, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    print(f"Page : {ecrire_page(texte) // 1024} Ko, dans {ici.site.relative_to(territoire.RACINE)}/")


if __name__ == "__main__":
    main()
