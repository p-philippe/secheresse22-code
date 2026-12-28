"""Niveau des nappes dans les trois mois : un bilan d'eau par nappe, essayé avec la pluie de chaque année passée.

1. Sol : un réservoir que la pluie remplit et que l'évaporation vide. Ce qui déborde rejoint la nappe, avec un retard.
2. Nappe : elle monte avec cette recharge et se vide d'autant plus vite qu'elle est haute (réservoir exponentiel).
3. Départ : dernier niveau mesuré. Suite : pluie normale des trois mois, 25 % de moins ou 25 % de plus, répartie dans le
   temps comme chacune des années depuis 1991 : une trentaine de niveaux possibles pour chaque quantité.
4. Recalage : droite entre niveaux calculés et mesurés à la même saison ; ses écarts donnent la marge d'erreur.
"""
import itertools

import numpy as np
import pandas as pd

import indicateurs as ind

PAS = np.arange(15, 91, 15)  # échéances, en jours
JOURS = int(PAS[-1])
PLUIES = (0.75, 1, 1.25)  # pluie faible, moyenne, forte : part de la normale
SUR = 2 / 3  # nappe annoncée basse, ou normale, à partir de deux chances sur trois ; incertaine entre les deux
PLUIE_MAX = 3  # au-delà de trois fois la normale, on ne cherche plus
SOLS = np.array(list(itertools.product((50, 90, 150, 220), (1, 15, 40))), float)  # eau retenue par le sol (mm), retard (jours)
FENETRE = 30  # recalage sur les départs à 30 jours près de la même date


def par_jour(mois, date):
    """Totaux mensuels étalés sur les jours ; le mois en cours s'arrête à la date."""
    j = pd.date_range(mois.index[0].start_time, date)
    m = j.to_period("M")
    return mois.reindex(m).to_numpy(float) / pd.Series(1, m).groupby(level=0).sum().reindex(m).to_numpy()


def recharge(pluie, etp, reserve, retard, sol=None, attente=None):
    """Eau qui atteint la nappe chaque jour (mm), réserve du sol et eau en route. Le temps est sur le dernier axe."""
    sol = reserve if sol is None else sol
    attente = np.maximum(pluie - etp, 0).mean(-1) if attente is None else attente
    sortie = []
    for p, e in zip(np.moveaxis(pluie, -1, 0), np.moveaxis(etp, -1, 0)):
        sol = sol + p - e * np.minimum(1, 2 * sol / reserve)
        deborde, sol = np.maximum(sol - reserve, 0), np.clip(sol, 0, reserve)
        attente = attente + (deborde - attente) / retard
        sortie.append((attente, sol))
    r, s = zip(*sortie)
    return np.stack(r, -1), np.stack(s, -1)


def simule(reglage, depart, r):
    """Niveau à chaque échéance (dernier axe), en écart au niveau médian. r : recharge des 90 jours suivants."""
    gain, vidange, ampleur = np.exp(reglage)
    y, sortie = np.exp(-depart / ampleur), []
    for i in range(JOURS):
        y = (y + vidange) * np.exp(-gain * r[..., i])
        if i + 1 in PAS:
            sortie.append(-ampleur * np.log(y))
    return np.stack(sortie, -1)


def regle(depart, r, mesure):
    """Réglage qui rapproche le mieux le calcul des mesures : essais grossiers, puis pas de plus en plus fins."""
    def erreur(reglage):
        with np.errstate(all="ignore"):
            e = np.nansum((simule(reglage, depart, r) - mesure) ** 2)
        return e if np.isfinite(e) else np.inf
    s = np.nanstd(depart)
    essais = [np.array(e) for e in itertools.product((-5.5, -4, -2.5), (-6, -4.5, -3), np.log((s / 2, s * 1.5)))]
    erreurs = [erreur(e) for e in essais]
    mieux, e = essais[int(np.argmin(erreurs))], min(erreurs)
    pas = 0.6
    while pas > 0.03:
        voisins = [mieux + pas * v for v in np.vstack([np.eye(3), -np.eye(3)])]
        erreurs = [erreur(v) for v in voisins]
        if min(erreurs) < e:
            mieux, e = voisins[int(np.argmin(erreurs))], min(erreurs)
        else:
            pas /= 2
    return e, mieux


def ecart(a, b):
    """Écart entre deux jours de l'année."""
    return np.minimum(abs(a - b), 365 - abs(a - b))


def complete(mois, recent):
    """Ajoute aux totaux mensuels les jours récents des mois pas encore publiés. recent : valeur de chaque jour."""
    r = recent[recent.index.to_period("M") > mois.index[-1]]
    return pd.concat([mois, r.groupby(r.index.to_period("M")).sum()])


class Nappe:
    """Modèle d'une nappe : niveau mesuré chaque jour, pluie et évaporation possible (ETP) de chaque mois."""

    def __init__(self, niveau, pluie, etp, date):
        self.jours = pd.date_range(pluie.index[0].start_time, date)
        self.p, self.e = par_jour(pluie, date), par_jour(etp, date)
        x = niveau[niveau.index <= date].dropna().asfreq("D")
        self.x, self.fin = x, x.index[-1]
        h = x.interpolate(limit=7).reindex(self.jours).to_numpy()
        self.base = np.nanmedian(h)
        self.h = h - self.base
        rs, sols = recharge(np.tile(self.p, (len(SOLS), 1)), np.tile(self.e, (len(SOLS), 1)), *SOLS.T)
        d = np.arange(0, len(h) - JOURS, 10)
        self.d = d[~np.isnan(self.h[d])]
        self.suite = self.d[:, None] + 1 + np.arange(JOURS)
        self.mesure = self.h[self.d[:, None] + PAS]
        regles = [regle(self.h[self.d], r[self.suite], self.mesure) for r in rs]
        n = int(np.argmin([e for e, _ in regles]))
        self.sol, self.reglage, self.r, self.reserve = SOLS[n], regles[n][1], rs[n], sols[n]
        self.calcul = simule(self.reglage, self.h[self.d], self.r[self.suite])
        self.annees, self.saison = self.jours[self.d].year.to_numpy(), self.jours[self.d].dayofyear.to_numpy()

    def meteo(self, i, sauf=(), decale=0):
        """Pluie et évaporation des 90 jours qui suivent la même date, chaque année passée complète. decale : jours après cette date."""
        jour = self.jours[i]
        debuts = [(jour - pd.DateOffset(years=jour.year - a) - self.jours[0]).days + 1 + decale
                  for a in range(self.jours[0].year, self.jours[-1].year + 1) if a not in sauf]
        t = np.array([k for k in debuts if k >= 0 and k + JOURS <= len(self.jours)])[:, None] + np.arange(JOURS)
        return self.p[t], self.e[t]

    def niveaux(self, i, sauf=(), total=None):
        """Niveaux possibles à partir du jour i : tableau [année de météo, erreur, échéance], et pluie de chaque année.

        total : quantité de pluie imposée (mm) ; chaque année ne donne alors que la répartition des pluies dans le temps.
        sauf : années laissées de côté, pour les essais sur le passé. None s'il y a moins de dix années pour le recalage.
        """
        p, e = self.meteo(i, sauf)
        if total is not None:
            p = p * total / p.sum(1, keepdims=True)
        plein = lambda v: np.full(len(p), v)
        r, _ = recharge(p, e, *self.sol, plein(self.reserve[i]), plein(self.r[i]))
        calcul = simule(self.reglage, plein(self.h[i]), r)
        ici = (ecart(self.saison, self.jours[i].dayofyear) <= FENETRE) & ~np.isin(self.annees, sauf) & ~np.isnan(self.mesure).any(1)
        if len(set(self.annees[ici])) < ind.ANNEES_MIN:
            return None, None
        sortie = []
        for k in range(len(PAS)):
            x, y = self.calcul[ici, k], self.mesure[ici, k]
            pente = max(np.cov(x, y)[0, 1] / np.var(x, ddof=1), 0)
            erreurs = y - y.mean() - pente * (x - x.mean())
            sortie.append((y.mean() + pente * (calcul[:, k] - x.mean()))[:, None] + erreurs)
        return np.stack(sortie, -1) + self.base, p.sum(1)

    def limites(self, i, sauf=(), pas=PAS):
        """Limites des cinq classes à chaque échéance, d'après toutes les années mesurées à la même saison."""
        jour = self.jours[i] + pd.DateOffset(years=self.fin.year - self.jours[i].year)
        cible = [jour + pd.Timedelta(days=int(k)) for k in pas]
        return np.array([ind.meme_saison(self.x[~self.x.index.year.isin(sauf)], j).quantile(list(ind.BORNES)) for j in cible])


def parts_des_pluies(nappe):
    """Part des années où la pluie des 90 jours suivants a été plus proche de chaque cas de PLUIES que des deux autres.

    Mêmes dates à quinze jours près, pour que le résultat ne saute pas d'un jour à l'autre.
    """
    i, bornes = nappe.jours.get_loc(nappe.fin), (np.array(PLUIES[1:]) + PLUIES[:-1]) / 2
    parts = []
    for decale in range(-15, 16, 5):
        pluie = nappe.meteo(i, decale=decale)[0].sum(1)
        parts.append(np.bincount(np.digitize(pluie / np.median(pluie), bornes), minlength=len(PLUIES)) / len(pluie))
    return np.mean(parts, 0)


def probabilites(parts):
    """Probabilité de chaque pluie, en % entiers dont le total est toujours 100."""
    v = np.asarray(parts) / np.sum(parts) * 100
    n = np.floor(v).astype(int)
    n[np.argsort(n - v, kind="stable")[:100 - n.sum()]] += 1
    return [int(k) for k in n]


def pluie_minimale(nappe, i, normale, limite, risque=1 - SUR):
    """Plus petite quantité de pluie (mm) qui ramène le risque d'être basse dans 3 mois à ce niveau ou moins.

    0 si la nappe n'a pas besoin de pluie, None si même PLUIE_MAX fois la normale ne suffit pas.
    """
    trop = lambda total: (nappe.niveaux(i, total=total)[0][..., -1] < limite).mean() > risque
    bas, haut = 0.0, PLUIE_MAX * normale
    if not trop(bas):
        return 0.0
    if trop(haut):
        return None
    while haut - bas > 0.2:
        milieu = (bas + haut) / 2
        bas, haut = (milieu, haut) if trop(milieu) else (bas, milieu)
    return haut


def prevoit(nappe):
    """Ce que devient la nappe selon la pluie. None sans mesure récente ou sans assez d'années.

    s : pour chaque pluie (faible, moyenne, forte), [risque en % d'être basse dans 3 mois, niveau à chaque échéance].
    f : fourchette toutes pluies confondues (8 chances sur 10), p : pluie des trois cas (mm), a : pluie des mêmes trois mois un an plus tôt.
    r : pluie minimale pour être normale dans 3 mois (deux chances sur trois) : [mm, % de la normale, années où il est tombé autant, années].
        None si hors d'atteinte.
    b : pluie en dessous de laquelle elle sera basse (deux chances sur trois), en % de la normale. None si hors d'atteinte.
    h : niveau mesuré tous les 5 jours depuis 90 jours, z : limites des couleurs tous les 15 jours, de 90 jours avant à 90 jours après.
    """
    if (nappe.jours[-1] - nappe.fin).days > 7:
        return None
    i = nappe.jours.get_loc(nappe.fin)
    n, pluie = nappe.niveaux(i)
    if n is None:
        return None
    z = nappe.limites(i, pas=np.arange(-JOURS, JOURS + 1, PAS[0]))
    normale = float(np.median(pluie))
    totaux = [normale * part for part in PLUIES]
    mini, basse = (pluie_minimale(nappe, i, normale, z[-1, 1], risque) for risque in (1 - SUR, SUR))
    cas = [nappe.niveaux(i, total=t)[0] for t in totaux]
    rond = lambda v: [None if np.isnan(a) else round(float(a), 2) for a in v]
    return {"d": str(nappe.fin.date()),
            "s": [[round(100 * float((c[..., -1] < z[-1, 1]).mean())), rond(np.median(c, (0, 1)))] for c in cas],
            "f": [rond(np.quantile(n, q, (0, 1))) for q in (0.1, 0.9)], "z": [rond(b) for b in z.T],
            "h": rond(nappe.h[i - JOURS:i + 1:5] + nappe.base),
            "r": None if mini is None else [round(mini), round(100 * mini / normale, 1), int((pluie >= mini).sum()), len(pluie)],
            "b": None if basse is None else round(100 * basse / normale, 1),
            "p": [round(t) for t in totaux], "a": round(float(pluie[-1]))}


def pluie_passee(nappe, premier_mois):
    """Pluie des trois derniers mois (90 jours finissant au dernier jour connu) et sa normale, en mm.

    premier_mois : pluie de chaque jour du mois où commencent ces 90 jours ; les mois suivants sont complets dans nappe.p.
    Normale : médiane des mêmes jours des années passées, où le premier et le dernier mois comptent au prorata de leurs jours.
    """
    fin, debut = nappe.jours[-1], nappe.jours[-JOURS]
    suivants = nappe.p[nappe.jours >= (debut.to_period("M") + 1).start_time].sum()
    fins = [(fin - pd.DateOffset(years=fin.year - a) - nappe.jours[0]).days + 1 for a in range(nappe.jours[0].year, fin.year)]
    passe = [nappe.p[k - JOURS:k].sum() for k in fins if k >= JOURS]
    return [round(float(premier_mois[debut:].sum() + suivants)), round(float(np.median(passe)))]


def essais(nappe):
    """Rejoue chaque année passée à la même saison sans la montrer au recalage, avec la quantité de pluie vraiment tombée.

    Rend une ligne par essai : [année, risque annoncé, basse ou non trois mois après, écart en m, dans la fourchette ou non].
    """
    lignes = []
    proches = ecart(nappe.saison, nappe.fin.dayofyear) <= 15
    for k in np.where(proches & ~np.isnan(nappe.mesure[:, -1]))[0]:
        i, a = nappe.d[k], nappe.annees[k]
        sauf = (a - 1, a, a + 1)
        n, _ = nappe.niveaux(i, sauf)
        if n is None:
            continue
        vrai, z = nappe.mesure[k, -1] + nappe.base, nappe.limites(i, sauf, PAS[-1:])[0, 1]
        cas = nappe.niveaux(i, sauf, nappe.p[nappe.suite[k]].sum())[0][..., -1]
        bas, haut = np.quantile(n[..., -1], (0.1, 0.9))
        lignes.append([int(a), float((cas < z).mean()), bool(vrai < z), abs(float(np.median(cas) - vrai)), bool(bas <= vrai <= haut)])
    return lignes
