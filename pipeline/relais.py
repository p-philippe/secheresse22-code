"""Relais de SIM2 : quand Météo-France ne publie plus la pluie et le sol, prolonge le dernier fichier de quelques jours.

Pluie : pluviomètres de Météo-France (données climatologiques de base), interpolés sur les mailles de 8 km.
Sol : humidité et indice de sécheresse calculés à partir de cette pluie ; les réglages sont tirés du dernier fichier SIM2.
Ces jours sont provisoires : le fichier SIM2 suivant les remplace.

Essai sur 116 départs de 2026, stations des départements 22, 29, 35 et 56 : écart moyen de 0,5 mm par jour et par maille pour
la pluie, sans biais ; couleur du sol identique à SIM2 dans 91 % des cas après 3 jours, 82 % après 7 (87 % et 73 % en gardant
le dernier sol connu).
"""
import numpy as np
import pandas as pd

import territoire

JOURS_MAX = 7       # au-delà, le sol calculé s'éloigne trop de SIM2
STATIONS_MIN = 10
HEURES_MIN = 21     # le fichier horaire, écrit vers 6 h UTC, s'arrête 2 ou 3 heures avant la fin du jour climatologique
CLE = ["LAMBX", "LAMBY"]


def par_heure(h):
    """Pluie de chaque jour climatologique, de 6 h à 6 h UTC le lendemain ; l'heure du fichier est celle de la fin de mesure."""
    fin = pd.to_datetime(h["AAAAMMJJHH"].astype(str), format="%Y%m%d%H")
    h = h.assign(jour=(fin - pd.Timedelta(hours=7)).dt.normalize()).dropna(subset=["RR1"])
    t = h.groupby(["jour", "NUM_POSTE"])["RR1"].agg(["sum", "count"])
    return t["sum"][t["count"] >= HEURES_MIN].unstack()


def interpole(mesures, lieux, mailles):
    """Moyenne des six stations les plus proches de chaque maille, pondérée par l'inverse de la distance."""
    m = mesures.dropna()
    s = lieux.loc[m.index]
    lat, lon = mailles["lat"].to_numpy()[:, None], mailles["lon"].to_numpy()[:, None]
    km = 111.3 * np.hypot((lon - s["LON"].to_numpy()) / territoire.ici.etirement, lat - s["LAT"].to_numpy())
    rang = np.argsort(km, axis=1)[:, :6]
    poids = 1 / np.take_along_axis(km, rang, 1).clip(1)
    return (m.to_numpy()[rang] * poids).sum(1) / poids.sum(1)


def facteurs(pluie, etp, sol):
    """Ce qui fait varier l'humidité du sol en un jour : pluie, évaporation, sol déjà humide, écoulement au-delà de 1."""
    trop = np.maximum(sol - 1, 0)
    return np.stack([np.ones_like(sol), pluie, pluie * sol, np.sqrt(pluie), etp, etp * sol, sol, trop, trop * pluie], -1)


def ajuste(x, y):
    """Moindres carrés, légèrement freinés pour rester stables quand il a peu plu."""
    echelle = np.abs(x).max(0) + 1e-9
    x = x / echelle
    return np.linalg.solve(x.T @ x + 1e-5 * len(x) * np.eye(x.shape[1]), x.T @ y) / echelle


def prolonge(recent, mailles, pluies):
    """Ajoute à SIM2 les jours de « pluies » (liste de tableaux, une valeur par maille), à la suite du dernier connu."""
    r = recent.merge(mailles[CLE], on=CLE)
    r = r.assign(jour=pd.to_datetime(r["DATE"].astype(str)), pluie=r["PRENEI"] + r["PRELIQ"])
    cles = list(zip(mailles["LAMBX"], mailles["LAMBY"]))
    pluie, etp, sol, indice = (r.pivot(index="jour", columns=CLE, values=c)[cles] for c in ("pluie", "ETP", "SWI", "SSWI_10J"))
    dernier = sol.index[-1]
    pluie, etp, sol, indice = (t.to_numpy(float) for t in (pluie, etp, sol, indice))
    x = facteurs(pluie[1:], etp[1:], sol[:-1])
    reglages = ajuste(x.reshape(-1, x.shape[-1]), np.diff(sol, axis=0).ravel())
    # L'indice suit l'humidité moyenne sur 10 jours, et la saison : pente commune à toutes les mailles, sur 30 jours.
    dix = np.stack([sol[i - 9:i + 1].mean(0) for i in range(len(sol) - 30, len(sol))])
    recul = np.broadcast_to(np.arange(-29.0, 1)[:, None], dix.shape)
    pentes = ajuste(np.stack([(dix - dix[-1]).ravel(), recul.ravel()], -1), (indice[-30:] - indice[-1]).ravel())
    evaporation, jours, ajouts = etp[-7:].mean(0), list(sol[-10:]), []
    for n, eau in enumerate(pluies, 1):
        jours.append(np.clip(jours[-1] + facteurs(eau, evaporation, jours[-1]) @ reglages, 0, 1.6))
        ajouts.append(mailles[CLE].assign(DATE=int((dernier + pd.Timedelta(days=n)).strftime("%Y%m%d")), PRENEI=0.0, PRELIQ=eau, ETP=evaporation,
                                          SWI=jours[-1], SSWI_10J=indice[-1] + pentes[0] * (np.mean(jours[-10:], 0) - dix[-1]) + pentes[1] * n))
    return pd.concat([recent, *ajouts], ignore_index=True)


def jours_suivants(mesures, dernier):
    """Jours à ajouter après le dernier de SIM2 : sans trou, assez de stations, sept au plus."""
    jours = []
    for n in range(1, JOURS_MAX + 1):
        j = dernier + pd.Timedelta(days=n)
        if j not in mesures.index or mesures.loc[j].count() < STATIONS_MIN:
            break
        jours.append(j)
    return jours


def attendu(maintenant):
    """Dernier jour que SIM2 doit contenir : la veille, publiée vers 8 h UTC."""
    return maintenant.normalize() - pd.Timedelta(days=1 if maintenant.hour >= 8 else 2)


def complete(recent, mailles, lire, maintenant):
    """SIM2, prolongé s'il est en retard. lire : donne la pluie des stations et leur position. Stations illisibles : SIM2 seul."""
    dernier = pd.Timestamp(str(recent["DATE"].max()))
    if dernier >= attendu(maintenant):
        return recent
    try:
        mesures, lieux = lire()
        jours = jours_suivants(mesures, dernier)
        if not jours:
            print(f"SIM2 s'arrête au {dernier.date()} : pas encore de jour complet aux stations")
            return recent
        suite = prolonge(recent, mailles, [interpole(mesures.loc[j], lieux, mailles) for j in jours])
    except Exception as e:
        print(f"Relais de SIM2 impossible ({e}) : données au {dernier.date()}")
        return recent
    print(f"SIM2 s'arrête au {dernier.date()} : relais des stations jusqu'au {jours[-1].date()}")
    return suite
