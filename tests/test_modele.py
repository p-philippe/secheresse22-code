import copy
import json
import re
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path

import numpy as np
import pandas as pd

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "pipeline"))
import construire
import indicateurs as ind
import nappes as modele
import sources
import territoire


class Calculs(unittest.TestCase):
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


    def test_situation_du_jour(self):
        """Une crue de fin de période se voit au jour, pas dans la moyenne de trente jours."""
        jours = pd.date_range("2000-01-01", "2027-01-05")
        x = pd.Series(1.0 + 0.1 * np.sin(np.arange(len(jours))), jours)
        x.iloc[-29:] = 0.2
        x.iloc[-1] = 3.0
        s = ind.serie_station(x, jours[-1], 2)
        self.assertEqual((s["k"][-2:], s["q"][-1], s["dj"], s["j"][-2:], len(s["b"])), ([0, 4], 100, "2027-01-05", [0.2, 3.0], 31))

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


class Territoires(unittest.TestCase):
    def tearDown(self):
        territoire.choisir("22")

    def test_cadre_d_un_autre_departement(self):
        """Tout le contour tient dans la carte, centré, sans déformation ; les Côtes-d'Armor gardent leur cadre."""
        contour = [(8.53, 41.33), (9.41, 41.33), (9.41, 42.39), (8.53, 42.39)]  # plus haut que large
        t = territoire.choisir("2a")
        t.cadrer(contour)
        x, y = zip(*(construire.xy(*p) for p in contour))
        self.assertTrue(0 < min(x) and max(x) < 1000 and 0 < min(y) and max(y) < 750)
        self.assertAlmostEqual(min(x), 1000 - max(x), 6)
        self.assertAlmostEqual(min(y), 750 - max(y), 6)
        self.assertAlmostEqual((max(x) - min(x)) / (max(y) - min(y)), 0.88 * np.cos(np.radians(41.86)) / 1.06, 6)
        self.assertEqual((t.site.name, t.base.name), ("2A", "eau2A.sqlite"))
        t = territoire.choisir("22")
        t.cadrer(contour)
        self.assertEqual((t.ouest, t.nord, t.est, t.site.name), (-3.70, 48.93, -1.88, "site"))

    def test_numero_refuse(self):
        self.assertEqual(territoire.Territoire(7).code, "07")
        for code in ("20", "96", "974", "Rennes", "75", "../22"):
            with self.assertRaises(ValueError):
                territoire.Territoire(code)

    def test_points_du_contour(self):
        self.assertEqual(sources.points([[[1, 2], [3, 4]], [[[5, 6]]]]), [[1, 2], [3, 4], [5, 6]])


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
        for couche in d["mailles"].values():
            self.assertTrue(all(len(s["v"]) == 13 and None not in s["v"] for s in couche))
        for n, mini in (("rivieres", 25), ("nappes", 10), ("petits", 1)):
            self.assertGreaterEqual(len(d[n]), mini)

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
        """Risque entre 0 et 100 ; page et base identiques ; essais présents."""
        prevues = [p for p in self.d["nappes"] if p["e"]]
        self.assertTrue(prevues)
        for p in prevues:
            self.assertTrue(all(0 <= s[0] <= 100 and len(s[1]) == 6 for s in p["e"]["s"]), p["n"])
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
