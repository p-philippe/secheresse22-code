"""Calcul des indicateurs. Chaque valeur est classée face à la même période des années passées."""
import numpy as np
import pandas as pd

BORNES = (0.1, 0.3, 0.7, 0.9)  # très bas | bas | normal | haut | très haut
ANNEES_MIN = 10
NIVEAUX = {"vigilance": 1, "alerte": 2, "alerte_renforcee": 3, "crise": 4}


def restrictions(par_eau):
    """Niveaux (0 à 4) pour l'eau du robinet, de rivière et de nappe.

    VigiEau laisse parfois une origine vide alors que l'arrêté la vise aussi : si une autre origine est restreinte,
    une case vide donne None (non renseigné), et non 0 (aucune restriction).
    """
    niveaux = [NIVEAUX[n] if (n := par_eau.get(eau)) else None for eau in ("AEP", "SUP", "SOU")]
    return niveaux if any(niveaux) else [0, 0, 0]


def classe(position):
    return int(np.searchsorted(BORNES, position, side="right"))


def position(valeur, passe):
    """Part des années passées plus basses que la valeur (0 = record bas, 1 = record haut)."""
    passe = np.asarray(passe, float)
    return float((np.sum(passe < valeur) + 0.5 * np.sum(passe == valeur) + 0.5) / (len(passe) + 1))


def periodes(date):
    """Les douze derniers mois complets, puis les trente derniers jours."""
    fin = date.to_period("M") if (date + pd.Timedelta(days=1)).day == 1 else date.to_period("M") - 1
    return list(pd.period_range(end=fin, periods=12, freq="M"))


def _case(valeur, passe, chiffres):
    if np.isnan(valeur) or len(passe) < ANNEES_MIN:
        return None, None, None
    return round(float(valeur), chiffres), round(float(np.median(passe)), chiffres), classe(position(valeur, passe))


def rang(valeur, passe):
    """Position de 0 (record bas) à 100 (record haut), 50 = habituel."""
    return None if np.isnan(valeur) or len(passe) < ANNEES_MIN else round(100 * position(valeur, passe))


def meme_saison(x, jour, marge=15):
    """Valeurs des années passées à 15 jours près de la même date ; vide s'il y a moins de dix années."""
    morceaux = []
    for annee in range(x.index[0].year, jour.year):
        centre = jour - pd.DateOffset(years=jour.year - annee)
        m = x[centre - pd.Timedelta(days=marge):centre + pd.Timedelta(days=marge)].dropna()
        if len(m) > marge:
            morceaux.append(m)
    return pd.concat(morceaux) if len(morceaux) >= ANNEES_MIN else x.iloc[:0]


def serie_jour(x, date, chiffres):
    """Dernière mesure journalière et courbe des trente derniers jours, avec la valeur habituelle de chaque jour."""
    x = x.dropna().asfreq("D")
    dernier = x.index[-1]
    if (date - dernier).days > 7:
        return (None, None, None, None), {}
    passe = meme_saison(x, dernier)
    cas = (*_case(x.iloc[-1], passe, chiffres), rang(x.iloc[-1], passe))
    arrondi = lambda v: None if np.isnan(v) else round(float(v), chiffres)
    jours = pd.date_range(end=dernier, periods=31)
    return cas, {"dj": str(dernier.date()), "j": [arrondi(x.get(j, np.nan)) for j in jours],
                 "b": [arrondi(meme_saison(x, j).median()) for j in jours]}


def annee(x, depart, seuils, chiffres):
    """Débit de chaque jour depuis le départ, limites des couleurs tous les 5 jours, et jours passés sous chaque seuil de sécheresse."""
    x = x.dropna().asfreq("D")
    arrondi = lambda v: None if np.isnan(v) else round(float(v), chiffres)
    limites = [meme_saison(x, j).quantile(list(BORNES)) for j in pd.date_range(depart, x.index[-1] + pd.Timedelta(days=4), freq="5D")]
    trois = x.rolling(3).mean()[depart:]
    return {"d": str(depart.date()), "v": [arrondi(v) for v in x[depart:]], "z": [[arrondi(v) for v in b] for b in zip(*limites)],
            "t": arrondi(trois.iloc[-1]), "s": [[a, seuils[a], int((trois < seuils[a]).sum())] for a in sorted(seuils)]}


def serie_station(x, date, chiffres, dernier=None):
    """Valeur, médiane, classe et rang d'une station pour chaque période, puis le suivi jour par jour.

    date : fin des périodes, la même pour toutes les couches. dernier : fin du suivi, si la mesure va plus loin que la pluie.
    """
    complet, x = x, x[x.index <= date].asfreq("D")
    mensuel = x.resample("MS").agg(["mean", "count"])
    mensuel = mensuel["mean"].where(mensuel["count"] >= 20)
    cases = []
    for p in periodes(date):
        passe = mensuel[(mensuel.index.month == p.month) & (mensuel.index.year < p.year)].dropna()
        v = mensuel.get(p.start_time, np.nan)
        cases.append((*_case(v, passe, chiffres), rang(v, passe)))
    glisse = x.rolling(30, min_periods=20).mean()
    passe = glisse[(glisse.index.month == date.month) & (glisse.index.day == date.day) & (glisse.index.year < date.year)].dropna()
    v = glisse.asof(date) if (date - x.index[-1]).days <= 20 else np.nan
    cases.append((*_case(v, passe, chiffres), rang(v, passe)))
    dernier = dernier or date
    cas, suivi = serie_jour(complet[complet.index <= dernier], dernier, chiffres)
    cases.append(cas)
    return dict(zip("vmkq", (list(t) for t in zip(*cases)))) | suivi


def tranches(heures, depart, pas=3):
    """Regroupe la pluie horaire par tranches de 3 heures, à l'heure de Paris."""
    debuts = pd.date_range(pd.Timestamp(depart, tz="UTC"), periods=heures.shape[1], freq="h").tz_convert("Europe/Paris").tz_localize(None)
    return heures.T.groupby(debuts.floor(f"{pas}h")).sum().T


def phi(z):
    from math import erf, sqrt
    return 0.5 * (1 + erf(z / sqrt(2)))


def mois_manquants(mois, recent, date):
    """Complète le fichier mensuel, publié avec retard, à partir du fichier quotidien."""
    ajouts = []
    for p in periodes(date):
        d = p.year * 100 + p.month
        if (mois["DATE"] == d).any():
            continue
        r = recent[recent["DATE"] // 100 == d]
        if r["DATE"].nunique() < p.days_in_month:
            raise RuntimeError(f"SIM2 : le mois {p} est incomplet")
        g = r.assign(PRETOTM=r["PRENEI"] + r["PRELIQ"]).sort_values("DATE").groupby(["LAMBX", "LAMBY"])
        m = g.agg(PRETOTM=("PRETOTM", "sum"), SWI=("SWI", "mean"), SSWI1=("SSWI_10J", "mean"))
        ajouts.append(m.reset_index().assign(DATE=d))
    return pd.concat([mois, *ajouts], ignore_index=True)


def cumul_douze_mois(mois, recent, avant, date):
    """Pluie des douze mois finissant à chaque période, pour une maille ; la dernière va jusqu'au dernier jour connu.

    mois : pluie mensuelle, index année-mois. recent, avant : pluie de chaque jour, cette année et un an plus tôt.
    """
    douze = mois.rolling(12).sum()
    de_saison = lambda x, p: x[(x.index.month == p.month) & (x.index.year < p.year)].dropna()
    cases = [_case(douze[p], de_saison(douze, p), 0) for p in periodes(date)]
    debut, courant = date - pd.DateOffset(years=1) + pd.Timedelta(days=1), date.to_period("M")
    if courant == periodes(date)[-1]:
        return cases + cases[-1:]
    valeur = avant[debut:].sum() + mois[periodes(date)[1]:periodes(date)[-1]].sum() + recent[courant.start_time:date].sum()
    # Années passées : le mois coupé en deux compte au prorata de ses jours.
    reste = 1 - date.day / courant.days_in_month
    passe = douze + reste * (mois.shift(12) - mois)
    return cases + [_case(valeur, de_saison(passe, courant), 0)]


def pluie_par_jour(t):
    """Pluie de chaque jour d'une maille, neige comprise."""
    return pd.Series((t["PRENEI"] + t["PRELIQ"]).to_numpy(), pd.to_datetime(t["DATE"].astype(str))).sort_index()


def ciel(mois, recent, avant, grille, date):
    """Pluie, pluie sur douze mois et humidité du sol par maille de 8 km."""
    m = mois_manquants(mois, recent, date).merge(grille[["LAMBX", "LAMBY"]], on=["LAMBX", "LAMBY"])
    m = m.rename(columns={"PRETOTM": "pluie", "SWI": "sol"})
    r = recent.merge(grille[["LAMBX", "LAMBY"]], on=["LAMBX", "LAMBY"])
    r["jour"] = pd.to_datetime(r["DATE"].astype(str))
    r["pluie"] = r["PRENEI"] + r["PRELIQ"]
    cle = ["LAMBX", "LAMBY"]
    par_jour = lambda t: {k: g.set_index("jour")["pluie"].sort_index() for k, g in t.groupby(cle)}
    jours = par_jour(r)
    jours_avant = par_jour(avant.assign(jour=pd.to_datetime(avant["DATE"].astype(str)), pluie=avant["PRENEI"] + avant["PRELIQ"]))
    r = r[(r["jour"] <= date) & (r["jour"] > date - pd.Timedelta(days=30))]
    trente = r.groupby(cle).agg(pluie=("pluie", "sum"), sol=("SWI", "mean"))
    indice = r[r["jour"] == r["jour"].max()].set_index(cle)["SSWI_10J"]
    # Référence des trente derniers jours : mois passés, au prorata des jours.
    parts = pd.Series(pd.date_range(end=date, periods=30)).dt.to_period("M").value_counts()
    par_maille = {k: g.set_index("DATE") for k, g in m.groupby(cle)}
    sortie = {"pluie": [], "cumul": [], "sol": []}
    for k in zip(grille["LAMBX"], grille["LAMBY"]):
        g = par_maille[k]
        mensuel = g["pluie"].set_axis(pd.PeriodIndex(g.index.astype(str), freq="M")).sort_index().asfreq("M")
        sortie["cumul"].append(dict(zip("vmk", (list(t) for t in zip(*cumul_douze_mois(mensuel, jours[k], jours_avant[k], date))))))
        for nom, chiffres in (("pluie", 0), ("sol", 2)):
            cases = []
            for p in periodes(date):
                d = p.year * 100 + p.month
                passe = g.loc[(g.index % 100 == p.month) & (g.index < d), nom]
                v, n, c = _case(g.loc[d, nom], passe, chiffres)
                if nom == "sol":
                    c = classe(phi(g.loc[d, "SSWI1"]))
                cases.append((v, n, c))
            passe = sum((g.loc[(g.index % 100 == p.month) & (g.index // 100 < p.year), nom].reset_index(drop=True)
                         * j / (30 if nom == "sol" else p.days_in_month)) for p, j in parts.items())
            v, n, c = _case(trente.loc[k, nom], passe.dropna(), chiffres)
            cases.append((v, n, classe(phi(indice[k])) if nom == "sol" else c))
            sortie[nom].append(dict(zip("vmk", (list(t) for t in zip(*cases)))))
    return sortie
