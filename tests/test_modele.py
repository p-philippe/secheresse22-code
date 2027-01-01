import copy
import json
import re
import sqlite3
import sys
import unittest
import urllib.error
from unittest import mock
from contextlib import closing
from pathlib import Path

import numpy as np
import pandas as pd

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "pipeline"))
import construire
import etat
import indicateurs as ind
import nappes as modele
import relais
import sources


class Calculs(unittest.TestCase):
    def lecture(self, maintenant):
        """Lecture du connecteur : chaque heure vaut son rang, datée à sa fin."""
        debut = int(maintenant.normalize().timestamp())
        return {"lu_le": maintenant.isoformat(), "time": [debut + 3600 * k for k in range(144)], "points": [[48.5, -2.8], [48.51, -2.77]],
                "pluie": [[10] * 144, list(range(144))], "communes": {"22278": 1}}

    def test_pluie_du_connecteur(self):
        midi = pd.Timestamp("2026-12-29T13:40Z")  # 14 h 40 à Paris : tranche de 12 h, soit 11 h UTC
        r = sources.pluie_commune(self.lecture(midi), midi)
        self.assertEqual((r["depart"], r["communes"], r["heures"].shape), ("2026-12-29T11", {"22278": 1}, (2, 102)))
        self.assertAlmostEqual(r["heures"].iloc[1, 0], 1.2)  # heure de 11 h à 12 h UTC, datée de 12 h
        self.assertAlmostEqual(r["grille"]["mm"].iloc[0], 102)

    def test_nappe_prolongee_par_le_direct(self):
        """Plus haut niveau de chaque jour fini, après la série journalière ; rien si les deux séries ne concordent pas."""
        jours = pd.DataFrame({"niveau": [10.0, 10.5], "profondeur": [5.0, 4.5]}, pd.to_datetime(["2026-12-20", "2026-12-21"]))
        mesure = lambda t, v: {"date_mesure": t, "niveau_eau_ngf": v, "profondeur_nappe": 15 - v}
        direct = [mesure("2026-12-20T03:00:00Z", 10.0), mesure("2026-12-21T00:00:00Z", 10.2), mesure("2026-12-21T23:00:00Z", 10.504),
                  mesure("2026-12-22T00:00:00Z", 10.6), mesure("2026-12-22T23:00:00Z", 10.9), mesure("2026-12-23T08:00:00Z", 11.0)]
        midi = pd.Timestamp("2026-12-23T12:00Z")
        r = sources.prolonge_nappe(jours, direct, midi)
        self.assertEqual([str(j.date()) for j in r.index], ["2026-12-20", "2026-12-21", "2026-12-22"])
        self.assertEqual(r["niveau"].tolist(), [10.0, 10.5, 10.9])
        self.assertAlmostEqual(r["profondeur"].iloc[-1], 4.1)
        self.assertEqual(len(sources.prolonge_nappe(jours, [], midi)), 2)
        self.assertEqual(len(sources.prolonge_nappe(jours, [m | {"niveau_eau_ngf": m["niveau_eau_ngf"] + 1} for m in direct], midi)), 2)

    def test_longues_series_du_connecteur(self):
        """Séries et mailles remises comme à la source ; un jour sans mesure reste absent."""
        r = {"lu_le": "x", "debut": "2026-12-20", "series": ["niveau", "profondeur"], "valeurs": [[10.0, None, 10.5], [5.0, None, None]], "direct": None}
        t = sources.nappe_reprise(r)
        self.assertEqual([str(j.date()) for j in t.index], ["2026-12-20", "2026-12-22"])
        self.assertTrue(np.isnan(t["profondeur"].iloc[1]))
        self.assertTrue(sources.nappe_reprise(r | {"debut": None, "valeurs": [[], []]}).empty)
        c = {"mailles": [[1, 2], [3, 4]], "dates": ["20261220", "20261221"], "colonnes": {"SWI": [[0.5, 0.6], [0.7, None]]}}
        s = sources.sim2_connecteur(c, {(1, 2)})
        self.assertEqual(s.values.tolist(), [[1, 2, 20261220, 0.5], [1, 2, 20261221, 0.6], [3, 4, 20261220, 0.7]])
        with self.assertRaises(RuntimeError):
            sources.sim2_connecteur(c, {(9, 9)})

    def test_secours_des_longues_series(self):
        """Connecteur muet ou trop ancien : la source est lue ici, et c'est dit."""
        vieux = json.dumps({"lu_le": str(pd.Timestamp.now("UTC") - pd.Timedelta(hours=30))}).encode()
        for reponse in (mock.Mock(side_effect=OSError("panne")), mock.Mock(return_value=vieux)):
            sources.lectures_directes.clear()
            with mock.patch.object(sources, "telecharger", reponse), mock.patch.object(sources, "hydro_directe", return_value="direct"):
                self.assertEqual(sources.hydro("J1"), "direct")
            self.assertEqual(sources.lectures_directes, {"Rivière J1"})
        sources.lectures_directes.clear()

    def test_annee_pas_encore_publiee(self):
        """Début d'année : ni le connecteur ni Météo-France n'ont le fichier, ce n'est pas une lecture directe."""
        absent = mock.Mock(side_effect=urllib.error.HTTPError("x", 404, "Not Found", {}, None))
        sources.lectures_directes.clear()
        with mock.patch.object(sources, "telecharger", absent):
            self.assertIsNone(sources.si_publie(sources.ciel, 2027, (0, 1, 0, 1), set()))
        self.assertEqual(absent.call_count, 2)
        self.assertEqual(sources.lectures_directes, set())

    def test_restrictions_du_connecteur(self):
        """Celles du jour sont reprises ; celles d'un autre jour ne passent jamais pour celles du jour."""
        r = {"jour": "2026-12-30", "communes": {"22001": {"AEP": "crise", "SUP": None, "SOU": None}, "22002": {"AEP": None, "SUP": None, "SOU": None, "jour": "2026-12-29"}}}
        for jour, attendu in (("2026-12-30", "2026-12-30"), ("2026-12-31", "direct")):
            with mock.patch.object(sources, "lire_connecteur", return_value=r), mock.patch.object(sources, "aujourd_hui", return_value=jour), \
                    mock.patch.object(sources, "restrictions_directes", return_value={"jour": "direct"}):
                lu = sources.restrictions()
            self.assertEqual(lu["jour"], attendu)
        self.assertEqual(sources.lectures_directes, {"Restrictions"})
        sources.lectures_directes.clear()

    def test_pluie_des_stations_du_connecteur(self):
        """Jour climatologique calculé avec les heures quand le fichier du jour ne l'a pas encore."""
        heures = pd.date_range("2026-12-24 07:00", "2026-12-25 06:00", freq="h").strftime("%Y%m%d%H").tolist()
        r = {"postes": {"22005003": [48.5, -3.4], "29001001": [48.2, -4.0]}, "jour": {"dates": ["20261223"], "valeurs": {"22005003": [3.2]}},
             "heure": {"dates": heures, "valeurs": {"22005003": [0.5] * 24, "29001001": [1.0] * 12 + [None] * 12}}}
        mesures, lieux = sources.pluviometres_repris(r)
        self.assertEqual(mesures[22005003].tolist(), [3.2, 12.0])
        self.assertEqual(lieux.loc[29001001].tolist(), [48.2, -4.0])
        self.assertFalse(29001001 in mesures and mesures[29001001].notna().any())  # trop d'heures manquantes

    def test_pluie_du_connecteur_refusee(self):
        midi = pd.Timestamp("2026-12-29T13:40Z")
        vieille, trouee = self.lecture(midi - pd.Timedelta(hours=4)), self.lecture(midi)
        trouee["pluie"][0][30] = None
        for r in (vieille, trouee):
            with self.assertRaises(RuntimeError):
                sources.pluie_commune(r, midi)

    def test_classement(self):
        passe = range(1, 31)
        self.assertEqual([ind.classe(ind.position(v, passe)) for v in (0, 5, 15, 25, 40)], [0, 1, 2, 3, 4])

    def test_periodes(self):
        p = ind.periodes(pd.Timestamp("2026-12-21"))
        self.assertEqual((str(p[0]), str(p[-1]), len(p)), ("2025-12", "2026-11", 12))
        self.assertEqual(str(ind.periodes(pd.Timestamp("2026-11-30"))[-1]), "2026-11")

    def test_station_seche(self):
        jours = pd.date_range("2005-01-01", "2026-12-21")
        x = pd.Series(np.where(jours.year == 2026, 0.5, 2 + (jours.year + 2) % 5 / 10), jours)
        s = ind.serie_station(x, jours[-1], 2)
        self.assertEqual((s["v"][-1], s["k"][-1], s["k"][0]), (0.5, 0, 2))

    def test_station_trop_courte_ou_muette(self):
        jours = pd.date_range("2022-01-01", "2026-12-21")
        self.assertEqual(set(ind.serie_station(pd.Series(1.0, jours), jours[-1], 2)["k"]), {None})

    def test_projection_aller_retour(self):
        lon, lat = construire.lonlat(construire.point(-2.76, 48.51))
        self.assertAlmostEqual(lon, -2.76, 3)
        self.assertAlmostEqual(lat, 48.51, 3)


    def test_carre_commun_avec_crues22(self):
        """Chaque commune prend le carré du connecteur, même quand son centre tombe hors du département."""
        codes, centres = sources.carres()
        g = sources.avec_carres(pd.DataFrame({"LAMBX": [centres[0][0], 1], "LAMBY": [centres[0][1], 2], "lat": [48.0, 48.1], "lon": [-3.0, -3.1]}))
        cles = list(zip(g["LAMBX"], g["LAMBY"]))
        self.assertEqual((len(codes), len(cles), len(set(cles)), cles[1]), (344, len(centres) + 1, len(cles), (1, 2)))
        self.assertTrue(set(codes.values()) <= set(cles))

    def test_situation_du_jour(self):
        """Une crue de fin de période se voit au jour, pas dans la moyenne de trente jours."""
        jours = pd.date_range("2000-01-01", "2027-01-05")
        x = pd.Series(1.0 + 0.1 * np.sin(np.arange(len(jours))), jours)
        x.iloc[-29:] = 0.2
        x.iloc[-1] = 3.0
        s = ind.serie_station(x, jours[-1], 2)
        self.assertEqual((s["k"][-2:], s["q"][-1], s["dj"], s["j"][-2:], len(s["b"])), ([0, 4], 100, "2027-01-05", [0.2, 3.0], 31))

    def test_rivieres_sans_attendre_la_pluie(self):
        """Pluie en retard de deux jours : le suivi va jusqu'au dernier débit, les périodes s'arrêtent à la pluie."""
        jours = pd.date_range("2000-01-01", "2027-01-01")
        x, date = pd.Series(np.arange(len(jours), dtype=float), jours), pd.Timestamp("2026-12-30")
        s, avant = ind.serie_station(x, date, 2, jours[-1]), ind.serie_station(x, date, 2)
        self.assertEqual((s["dj"], s["v"][-1]), ("2027-01-01", x.iloc[-1]))
        self.assertEqual((avant["dj"], avant["v"][-1]), ("2026-12-30", x[date]))
        self.assertEqual(s["v"][:-1], avant["v"][:-1])
        stations = [x, x, x[:-1], x[:"2026-11-01"]]  # une station en retard, une arrêtée
        self.assertEqual(construire.dernier_jour(stations, date), jours[-1])
        self.assertEqual(construire.dernier_jour([x[:-2], x[:-2], x], date), date)
        self.assertEqual(construire.dernier_jour([x[:-5]], date), date)

    def test_seuils_de_secheresse(self):
        """Le seuil porte sur la moyenne de trois jours : un seul jour bas ne compte pas."""
        x = pd.Series(1.0, pd.date_range("2010-01-01", "2026-12-21"))
        x["2026-08-01"], x["2026-09-01":"2026-09-05"] = 0.5, 0.1
        a = ind.annee(x, pd.Timestamp("2025-12-01"), {10: 0.2, 5: 0.5}, 3)
        self.assertEqual((len(a["v"]), a["t"], a["s"]), (386, 1.0, [[5, 0.5, 5], [10, 0.2, 3]]))
        self.assertEqual({len(z) for z in a["z"]}, {78})

    def test_mesure_trop_ancienne(self):
        jours = pd.date_range("2000-01-01", "2026-12-21")
        x = pd.Series(np.arange(len(jours), dtype=float), jours)
        self.assertIsNone(ind.serie_station(x[:-10], jours[-1], 2)["v"][-1])

    def test_tranches_de_trois_heures(self):
        t = ind.tranches(pd.DataFrame([[1.0] * 102]), "2026-12-22T06")
        self.assertEqual((str(t.columns[0]), t.iloc[0, 0], t.iloc[0, 1], t.iloc[0].sum()), ("2026-12-22 06:00:00", 2, 3, 102))

    def test_mois_publie_en_retard(self):
        jours = pd.date_range("2026-10-01", "2026-12-01")
        recent = pd.DataFrame({"LAMBX": 1, "LAMBY": 2, "DATE": jours.strftime("%Y%m%d").astype(int), "PRENEI": 0.0, "PRELIQ": 2.0,
                               "SWI": 0.4, "SSWI_10J": -1.0})
        passe = [p.year * 100 + p.month for p in ind.periodes(pd.Timestamp("2026-10-31"))]
        mois = pd.DataFrame({"LAMBX": 1, "LAMBY": 2, "DATE": passe, "PRETOTM": 5.0, "SWI": 0.5, "SSWI1": 0.0})
        n = ind.mois_manquants(mois, recent, jours[-1]).set_index("DATE").loc[202611]
        self.assertEqual((n["PRETOTM"], round(n["SWI"], 2)), (60, 0.4))
        with self.assertRaises(RuntimeError):
            ind.mois_manquants(mois, recent[recent["DATE"] > 20261110], jours[-1])


    def test_cumul_douze_mois(self):
        """Du 22 décembre au 21 décembre : 365 jours exactement ; et 12 mois pleins quand le mois est fini."""
        mois = pd.period_range("1991-01", "2026-11", freq="M")
        pluie = pd.Series([2.0 * p.days_in_month for p in mois], mois)
        un_an = lambda a, b: pd.Series(3.0, pd.date_range(a, b))
        c = ind.cumul_douze_mois(pluie, un_an("2026-10-23", "2026-12-21"), un_an("2025-12-01", "2025-12-31"), pd.Timestamp("2026-12-21"))
        self.assertEqual((len(c), c[-1][:2], c[-2][:2]), (13, (334 * 2 + 31 * 3, 730), (730, 730)))
        c = ind.cumul_douze_mois(pluie, un_an("2026-10-01", "2026-11-30"), un_an("2025-11-01", "2025-11-30"), pd.Timestamp("2026-11-30"))
        self.assertEqual((len(c), c[-1]), (13, c[-2]))
        self.assertEqual(ind.cumul_douze_mois(pluie, un_an("2024-01-01", "2024-02-28"), un_an("2023-02-01", "2023-02-28"), pd.Timestamp("2024-02-28"))[-1][0], 337 * 2 + 28 * 3)


class Relais(unittest.TestCase):
    """SIM2 en retard : la pluie des stations prolonge le dernier fichier."""
    @classmethod
    def setUpClass(cls):
        hasard, jours = np.random.default_rng(2), pd.date_range("2026-10-25", "2026-12-23")
        cls.mailles = pd.DataFrame({"LAMBX": [1, 1, 2], "LAMBY": [1, 2, 1], "lat": [48.2, 48.5, 48.8], "lon": [-3.4, -2.9, -2.3]})
        cls.pluie = hasard.gamma(0.5, 8, (len(jours) + 3, 3))
        sol = [np.array([0.5, 0.6, 0.7])]
        for eau in cls.pluie[1:]:  # sol fabriqué : la pluie le remplit, il se vide un peu
            sol.append(sol[-1] + 0.01 * eau * (1.2 - sol[-1]) - 0.02 * sol[-1])
        cls.sol = np.array(sol)
        dix = pd.DataFrame(cls.sol).rolling(10, min_periods=1).mean().to_numpy()
        cls.indice = 4 * (dix - 0.8)
        cls.recent = pd.concat([cls.mailles[["LAMBX", "LAMBY"]].assign(DATE=int(j.strftime("%Y%m%d")), PRENEI=0.0, PRELIQ=cls.pluie[i], ETP=0.5,
                                SWI=cls.sol[i], SSWI_10J=cls.indice[i]) for i, j in enumerate(jours)], ignore_index=True)
        cls.lieux = pd.DataFrame({"LAT": 48 + np.arange(12) / 12, "LON": -3.5 + np.arange(12) / 8}, index=range(12))
        cls.mesures = pd.DataFrame(5.0, pd.date_range("2026-12-01", "2026-12-25"), range(12))
        cls.midi = pd.Timestamp("2026-12-26 12:00")

    def test_sol_prolonge(self):
        """Le sol et son indice suivent la pluie, et les jours connus ne bougent pas."""
        s = relais.prolonge(self.recent, self.mailles, list(self.pluie[-3:]))
        pd.testing.assert_frame_equal(s[:len(self.recent)], self.recent)
        ajout = s[len(self.recent):]
        self.assertEqual(ajout["DATE"].unique().tolist(), [20261224, 20261225, 20261226])
        np.testing.assert_allclose(ajout["PRELIQ"], self.pluie[-3:].ravel())
        np.testing.assert_allclose(ajout["SWI"], self.sol[-3:].ravel(), atol=0.01)
        np.testing.assert_allclose(ajout["SSWI_10J"], self.indice[-3:].ravel(), atol=0.1)

    def test_pluie_interpolee(self):
        self.assertTrue(np.allclose(relais.interpole(self.mesures.iloc[0], self.lieux, self.mailles), 5))
        m = pd.Series(np.arange(12.0))
        m[3] = np.nan  # station muette : ignorée
        v = relais.interpole(m, self.lieux, self.mailles)
        self.assertTrue(np.isfinite(v).all() and v[0] < v[1] < v[2])

    def test_jour_climatologique(self):
        """De 6 h à 6 h : la mesure finie à 7 h ouvre le jour, celle finie à 6 h ferme la veille. Trop d'heures manquantes : pas de total."""
        heures = pd.date_range("2026-12-24 07:00", "2026-12-26 04:00", freq="h")
        h = pd.DataFrame({"NUM_POSTE": 1, "AAAAMMJJHH": heures.strftime("%Y%m%d%H").astype(int), "RR1": 1.0})
        self.assertEqual(relais.par_heure(h)[1].tolist(), [24, 22])
        self.assertEqual(relais.par_heure(h[:-2])[1].tolist(), [24])

    def test_jours_ajoutes(self):
        """Sans trou, avec assez de stations, sept jours au plus."""
        n = lambda dernier, m=self.mesures: len(relais.jours_suivants(m, pd.Timestamp(dernier)))
        self.assertEqual((n("2026-12-23"), n("2026-12-25"), n("2026-12-10")), (2, 0, 7))
        troue = self.mesures.copy()
        troue.loc["2026-12-24", :4] = np.nan
        self.assertEqual(n("2026-12-23", troue), 0)

    def test_quand_le_relais_part(self):
        lire = lambda: (self.mesures, self.lieux)
        fin = lambda *a: relais.complete(self.recent, self.mailles, *a)["DATE"].max()
        self.assertEqual(fin(lire, self.midi), 20261225)
        self.assertEqual(fin(lire, pd.Timestamp("2026-12-24 09:00")), 20261223)  # SIM2 à l'heure
        self.assertEqual(fin(lire, pd.Timestamp("2026-12-25 05:12")), 20261223)  # avant la parution de 8 h : rien d'anormal

        def panne():
            raise OSError("stations illisibles")
        self.assertEqual(fin(panne, self.midi), 20261223)


class NappesTroisMois(unittest.TestCase):
    """Nappe fabriquée avec le modèle lui-même : il doit la retrouver."""
    @classmethod
    def setUpClass(cls):
        hasard, cls.date = np.random.default_rng(1), pd.Timestamp("2026-12-21")
        mois = pd.period_range("1991-01", "2026-12", freq="M")
        cls.pluie = pd.Series(hasard.gamma(4, [28 if p.month in (10, 11, 12, 1, 2) else 15 for p in mois]), mois)
        cls.etp = pd.Series([15.0 + 95 * np.sin(np.pi * (p.month - 1) / 12) ** 4 for p in mois], mois)
        r, _ = modele.recharge(modele.par_jour(cls.pluie, cls.date), modele.par_jour(cls.etp, cls.date), 90, 15)
        y, niveaux = 1.0, []
        for v in r:
            y = (y + np.exp(-4.0)) * np.exp(-np.exp(-3.5) * v)
            niveaux.append(50 - 0.8 * np.log(y))
        cls.niveau = pd.Series(niveaux, pd.date_range("1991-01-01", cls.date))["2003":]
        cls.nappe = modele.Nappe(cls.niveau, cls.pluie, cls.etp, cls.date)

    def test_mois_en_cours(self):
        """Le total du mois en cours tombe sur ses seuls jours connus."""
        j = modele.par_jour(self.pluie, self.date)
        self.assertAlmostEqual(j[-21:].sum(), self.pluie.iloc[-1])
        self.assertAlmostEqual(j.sum(), self.pluie.sum())

    def test_mois_pas_encore_publies(self):
        jours = pd.Series(2.0, pd.date_range("2026-10-23", self.date))
        c = modele.complete(self.pluie[:"2026-11"], jours)
        self.assertEqual((str(c.index[-1]), c.iloc[-1], c.iloc[-2]), ("2026-12", 42, self.pluie["2026-11"]))

    def test_retrouve_la_nappe(self):
        essais = modele.essais(self.nappe)
        i = self.nappe.d[-1]
        calcul = self.nappe.calcul[-1] + self.nappe.base
        np.testing.assert_allclose(calcul, self.niveau.reindex(self.nappe.jours[i + modele.PAS]), atol=0.15)
        self.assertGreater(len({e[0] for e in essais}), 15)
        justes = np.mean([(r > 0.5) == b for _, r, b, _, _ in essais])
        self.assertGreater(justes, max(np.mean([not b for _, _, b, _, _ in essais]), 0.75))

    def test_la_pluie_fait_monter_la_nappe(self):
        e = modele.prevoit(self.nappe)
        (a, na), (b, nb), (c, nc) = e["s"]
        self.assertTrue(a >= b >= c and na[-1] < nb[-1] < nc[-1], e["s"])
        self.assertEqual((len(na), len(e["h"]), {len(z) for z in e["z"]}, e["d"]), (6, 19, {13}, "2026-12-21"))
        self.assertAlmostEqual(e["h"][-1], self.niveau.iloc[-1], 2)
        self.assertTrue(all(bas < m < haut for bas, m, haut in zip(e["f"][0], nb, e["f"][1])))

    def test_quantites_de_pluie(self):
        """Normale des 90 jours suivants, 25 % de moins, 25 % de plus ; et le total de l'an dernier."""
        e, i = modele.prevoit(self.nappe), len(self.nappe.jours) - 1
        totaux = self.nappe.meteo(i)[0].sum(1)
        self.assertEqual(e["p"], [round(np.median(totaux) * part) for part in (0.75, 1, 1.25)])
        self.assertEqual(e["a"], round(self.nappe.p[i - 364:i - 274].sum()))

    def test_pluie_des_trois_derniers_mois(self):
        """90 jours finissant le 21 décembre : du 23 septembre au 21 décembre, avec les vrais jours de septembre."""
        septembre = pd.Series(1.0, pd.date_range("2026-09-01", "2026-09-30"))
        mm, normale = modele.pluie_passee(self.nappe, septembre)
        self.assertEqual(mm, round(8 + self.pluie["2026-10":].sum()))
        p = pd.Series(self.nappe.p, self.nappe.jours)
        self.assertEqual(normale, round(np.median([p[f"{a}-09-23":f"{a}-12-21"].sum() for a in range(1991, 2026)])))

    def test_pluie_minimale(self):
        """Avec cette pluie, le risque demandé est atteint ; avec un peu moins, il est dépassé. Plus de sûreté demande plus de pluie."""
        i = len(self.nappe.jours) - 1
        normale = float(np.median(self.nappe.meteo(i)[0].sum(1)))
        risque = lambda mm, limite: (self.nappe.niveaux(i, total=mm)[0][..., -1] < limite).mean()
        limite = float(np.median(self.nappe.niveaux(i, total=normale)[0][..., -1]))
        mm, sure = (modele.pluie_minimale(self.nappe, i, normale, limite, r) for r in (0.5, 1 / 3))
        self.assertGreater(sure, mm)
        self.assertLessEqual(risque(sure, limite), 1 / 3)
        self.assertAlmostEqual(mm, normale, delta=2)
        self.assertLessEqual(risque(mm, limite), 0.5)
        self.assertGreater(risque(mm - 1, limite), 0.5)
        self.assertEqual(modele.pluie_minimale(self.nappe, i, normale, -1e9), 0)
        self.assertIsNone(modele.pluie_minimale(self.nappe, i, normale, 1e9))

    def test_probabilite_des_pluies(self):
        parts = modele.parts_des_pluies(self.nappe)
        self.assertAlmostEqual(parts.sum(), 1)
        self.assertGreater(parts.min(), 0)
        self.assertEqual(modele.probabilites([1, 1, 1]), [34, 33, 33])
        self.assertEqual(modele.probabilites([0.306, 0.362, 0.332]), [31, 36, 33])
        i, totaux = len(self.nappe.jours) - 1, pd.Series(self.nappe.p, self.nappe.jours)
        for decale in (-15, 15):  # mêmes dates, quinze jours avant et quinze jours après
            debut = pd.Timestamp("2010-12-22") + pd.Timedelta(days=decale)
            attendu = totaux[debut:debut + pd.Timedelta(days=89)].sum()
            self.assertAlmostEqual(self.nappe.meteo(i, decale=decale)[0].sum(1)[2010 - 1991], attendu)
        pareille = copy.copy(self.nappe)
        pareille.p = np.ones_like(self.nappe.p)  # même pluie chaque année : toujours le cas du milieu
        self.assertEqual(modele.parts_des_pluies(pareille).tolist(), [0, 1, 0])

    def test_annee_essayee_mise_de_cote(self):
        """Changer les mesures et la météo d'une année ne change rien à son propre essai."""
        i = self.nappe.d[(self.nappe.annees == 2015) & (abs(self.nappe.saison - 200) < 6)][0]
        sauf = (2014, 2015, 2016)
        avant, pluie = self.nappe.niveaux(i, sauf)
        limites = self.nappe.limites(i, sauf)
        ici, x = np.isin(self.nappe.annees, sauf), self.nappe.x
        try:
            mesure, self.nappe.mesure = self.nappe.mesure, np.where(ici[:, None], 99, self.nappe.mesure)
            self.nappe.x = x.where(~x.index.year.isin(sauf), 99)
            np.testing.assert_allclose(self.nappe.niveaux(i, sauf)[0], avant)
            np.testing.assert_allclose(self.nappe.limites(i, sauf), limites)
        finally:
            self.nappe.mesure, self.nappe.x = mesure, x
        self.assertEqual(len(pluie), 2026 - 1991 - 3 + 1)

    def test_pas_de_prevision_sans_mesures(self):
        self.assertIsNone(modele.prevoit(modele.Nappe(self.niveau[:-10], self.pluie, self.etp, self.date)))
        self.assertIsNone(modele.prevoit(modele.Nappe(self.niveau["2019":], self.pluie, self.etp, self.date)))


class Livraison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        page = (RACINE / "site" / "index.html").read_text(encoding="utf-8")
        cls.d = json.loads(re.search(r"const D=(\{.*\});\n", page).group(1))

    def test_couches_completes(self):
        d = self.d
        self.assertEqual(len(d["communes"]), 344)
        self.assertEqual(len(d["periodes"]), 14)
        self.assertGreaterEqual(d["date_rivieres"], d["date"])
        self.assertLessEqual(d["sim2"], d["date"])
        self.assertLessEqual(pd.Timestamp(d["date"]) - pd.Timestamp(d["sim2"]), pd.Timedelta(days=relais.JOURS_MAX))
        for couche in d["mailles"].values():
            self.assertTrue(all(len(s["v"]) == 13 and None not in s["v"] for s in couche))
        for n, mini in (("rivieres", 25), ("nappes", 10), ("petits", 1)):
            self.assertGreaterEqual(len(d[n]), mini)

    def test_resume_du_connecteur(self):
        """site/etat.json dit la même chose que la page."""
        r = json.loads((RACINE / "site" / "etat.json").read_text(encoding="utf-8"))
        self.assertIsInstance(r.pop("lectures_directes"), list)  # propres à la collecte du jour, absents de la page
        self.assertRegex(r.pop("restrictions_du"), r"^\d{4}-\d\d-\d\d$")
        self.assertEqual(r, json.loads(json.dumps(etat.resume(self.d))))
        self.assertEqual(len(r["communes"]), 344)
        for c in r["communes"].values():
            self.assertIn(c["riviere_proche"], r["rivieres"])
            self.assertIn(c["nappe_proche"], r["nappes"])

    def test_etat_dans_trois_mois(self):
        e = {"d": "2026-12-21", "p": [100, 200, 300], "s": [[90], [50], [10]], "b": 90, "r": [240, 120, 3, 35]}
        r = etat.dans_trois_mois(e, [30, 40, 30])
        self.assertEqual([x["etat"] for x in r["selon_la_pluie"].values()], ["basse", "incertaine", "normale"])
        self.assertEqual(r["risque_basse_pct"], 50)

    def test_mentions_legales(self):
        page = (RACINE / "site" / "index.html").read_text(encoding="utf-8")
        for texte in ("<h3>Mentions légales</h3><p>Ce site est édité à titre non professionnel", "Hébergeur : Vercel Inc., 440 N Barranca Avenue",
                      "Ce site mesure sa fréquentation avec Vercel Web Analytics, de façon anonyme et sans cookie publicitaire.",
                      '<script defer src="/frequentation.js"></script>'):
            self.assertEqual(page.count(texte), 1, texte)

    def test_prevision_par_tranches(self):
        for c in self.d["communes"]:
            v = self.d["pluies"][c["g"]]
            self.assertEqual(len(v), len(self.d["tranches"]))
            self.assertAlmostEqual(sum(v), c["p"], delta=2)

    def test_notice_complete(self):
        """Chaque indicateur a sa définition, ses règles et un lien vers sa source."""
        page = (RACINE / "web" / "page.html").read_text(encoding="utf-8")
        couches = re.findall(r"^ (\w+):\{n:'", page, re.M)
        definitions = page[page.index("const DEF={"):page.index("const lien=")]
        self.assertEqual(len(couches), 9)
        for k in couches:
            self.assertRegex(definitions, rf"(?m)^{k}:\['.+',\[.+\],(\[\[.+http.*\]|SIM|HYD|\[\[.+(HE|DG)\+.*\])\]")

    def test_stations_sous_barrage(self):
        """Débit réglé par un barrage : la mesure s'affiche, sans rang, couleur ni normale."""
        reglees = {s["c"]: s for s in self.d["rivieres"] if "r" in s}
        self.assertEqual(set(reglees), {"J1523020", "J5212120"})
        for s in reglees.values():
            self.assertTrue(any(v is not None for v in s["v"]))
            self.assertEqual({*s["k"], *s["q"], *s["m"]}, {None})

    def test_annee_des_rivieres(self):
        """Courbe de l'année jusqu'au dernier jour mesuré ; seuil d'une année sur dix plus bas que celui d'une sur cinq."""
        for r in self.d["rivieres"]:
            a = r["a"]
            self.assertEqual(str((pd.Timestamp(a["d"]) + pd.Timedelta(days=len(a["v"]) - 1)).date()), r["dj"])
            self.assertLessEqual(r["dj"], self.d["date_rivieres"])
            s = {ans: (debit, jours) for ans, debit, jours in a["s"]}
            if len(s) == 2:
                self.assertTrue(0 < s[10][0] < s[5][0] and s[10][1] <= s[5][1], r["n"])

    def test_restriction_non_renseignee(self):
        """Case vide à côté d'une eau restreinte : non renseigné. Aucune eau restreinte : 0."""
        self.assertEqual(ind.restrictions({"AEP": "crise", "SUP": "alerte_renforcee", "SOU": None}), [4, 3, None])
        self.assertEqual(ind.restrictions({"AEP": None, "SUP": "vigilance", "SOU": "alerte"}), [None, 1, 2])
        self.assertEqual(ind.restrictions({"AEP": None, "SUP": None, "SOU": None}), [0, 0, 0])
        self.assertEqual(ind.restrictions({}), [0, 0, 0])

    def test_restrictions_par_origine(self):
        """Robinet, rivière, nappe : un niveau de 0 à 4, ou rien si VigiEau ne le donne pas ; page et base identiques."""
        niveaux = {c["c"]: tuple(c["r"]) for c in self.d["communes"]}
        self.assertTrue(all(len(n) == 3 and set(n) <= {None, 0, 1, 2, 3, 4} for n in niveaux.values()))
        with closing(sqlite3.connect(RACINE / "donnees" / "eau22.sqlite")) as b:
            self.assertEqual(niveaux, {c: tuple(n) for c, *n in b.execute("SELECT code, restriction_potable, restriction_rivieres, restriction_nappes FROM communes")})

    def test_nappes_dans_trois_mois(self):
        """Risque entre 0 et 100 ; page et base identiques ; essais présents. Mesures de plus de 7 jours : aucune prévision, le reste est mis en ligne."""
        prevues = [p for p in self.d["nappes"] if p["e"]]
        ancien = (pd.Timestamp(self.d["date"]) - pd.Timestamp(self.d["date_nappes"])).days > 7
        self.assertEqual(not prevues, ancien, self.d["date_nappes"])
        for p in prevues:
            self.assertTrue(all(0 <= s[0] <= 100 and len(s[1]) == 6 for s in p["e"]["s"]), p["n"])
            self.assertTrue(all(v > 0 for v in p["e"]["t"]), p["n"])
            self.assertTrue(0 < p["e"]["p"][0] < p["e"]["p"][1] < p["e"]["p"][2])
            for (risque, _), pluie in zip(p["e"]["s"], (75, 100, 125)):  # l'état montré sur la carte suit le risque
                basse, normale = p["e"]["b"] is None or pluie < p["e"]["b"], p["e"]["r"] is not None and pluie >= p["e"]["r"][1]
                self.assertFalse(basse and normale, p["n"])
                self.assertTrue(risque >= 66 if basse else risque <= 34 if normale else 33 <= risque <= 67, (p["n"], risque, pluie))
            if p["e"]["r"]:
                mm, part, atteint, annees = p["e"]["r"]
                self.assertTrue(0 <= atteint <= annees and abs(part - 100 * mm / p["e"]["p"][1]) < 1.5, p["n"])
        with closing(sqlite3.connect(RACINE / "donnees" / "eau22.sqlite")) as b:
            self.assertEqual({(p["c"], s[0]) for p in prevues for s in p["e"]["s"]},
                             set(b.execute("SELECT nappe, risque_basse FROM nappes_3_mois WHERE risque_basse IS NOT NULL")))
            self.assertEqual(dict(zip(("faible", "normale", "forte"), self.d["chances"] or [])), dict(b.execute("SELECT * FROM pluies_3_mois")))
            self.assertTrue(not prevues or sum(self.d["chances"]) == 100)
            self.assertEqual({(p["c"], *(p["e"]["r"] or [None] * 4)) for p in prevues}, set(b.execute("SELECT * FROM nappes_pluie_minimale")))
            self.assertEqual(sum(n for n, _ in self.d["essais"]["n"]), b.execute("SELECT count(*) FROM nappes_essais").fetchone()[0])

    def test_entetes_de_securite(self):
        regles = json.loads((RACINE / "site" / "vercel.json").read_text())["headers"]
        entetes = {h["key"].lower(): h["value"] for r in regles if r["source"] == "/(.*)" for h in r["headers"]}
        self.assertIn("frame-ancestors 'none'", entetes["content-security-policy"])
        self.assertEqual((entetes["x-frame-options"], entetes["x-content-type-options"]), ("DENY", "nosniff"))

    def test_mailles_des_communes(self):
        c = self.d["communes"]
        self.assertTrue(all(0 <= x["m"] < len(self.d["mailles"]["pluie"]) for x in c))

    def test_base_identique_a_la_page(self):
        with closing(sqlite3.connect(RACINE / "donnees" / "eau22.sqlite")) as b:
            n = b.execute("SELECT count(*) FROM mesures WHERE couche='rivieres' AND periode='30j' AND classe<2").fetchone()[0]
            self.assertEqual(n, sum(x["k"][-2] is not None and x["k"][-2] < 2 for x in self.d["rivieres"]))
            self.assertEqual(b.execute("SELECT count(*) FROM communes").fetchone()[0], 344)


if __name__ == "__main__":
    unittest.main()
