"""Collecte des données publiques, avec cache local dans donnees/cache."""
import gzip
import io
import json
import re
import sqlite3
import time
import zipfile
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import numpy as np
import pandas as pd

import relais
import territoire

HUBEAU = "https://hubeau.eaufrance.fr/api"
METEO = "https://meteofrance.s3.sbg.io.cloud.ovh.net/data/REF_CC"
PREMIERE_ANNEE_METEO = 1991
# Lectures communes à Crues 22, Ruissellement 22 et Eau 22.
CONNECTEUR = "https://crues22-mcp-git.vercel.app/commun/"
LECTURE_MAX = pd.Timedelta(hours=26)  # lecture plus ancienne refusée : la source est alors lue ici
HEURES_PREVUES = 102
DEPARTEMENTS_PLUIE = ("22", "29", "35", "56")  # les carrés du bord prennent aussi les stations voisines
JOURS_COMMUNS = 10  # jours relus pour vérifier que les mesures en direct d'une nappe prolongent bien la série journalière


def telecharger(url, essais=4):
    for i in range(essais):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "demonstrateur-secheresse"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:
            if i == essais - 1 or getattr(e, "code", None) == 404:
                raise
            time.sleep(2 ** (i + 1))


def lire_json(url, **parametres):
    if parametres:
        url += "?" + urllib.parse.urlencode(parametres)
    return json.loads(telecharger(url))


lectures_directes = set()  # séries que le connecteur n'a pas données, dites dans site/etat.json


def par_connecteur(nom, reprise, directe):
    """Une longue série : celle que garde le connecteur Crues 22 ; à défaut, la source elle-même."""
    try:
        return reprise()
    except Exception as e:
        print(f"{nom} : lecture directe, connecteur non repris ({e})")
        valeur = directe()  # source sans ce fichier non plus (404, année pas encore publiée) : rien n'a été lu ici, rien à signaler
        lectures_directes.add(nom)
        return valeur


def lire_connecteur(quoi, **parametres):
    r = json.loads(telecharger(f"{CONNECTEUR}{quoi}.json?{urllib.parse.urlencode(parametres)}", essais=2))
    if pd.Timestamp.now("UTC") - pd.Timestamp(r["lu_le"]) > LECTURE_MAX:
        raise RuntimeError(f"lecture du {r['lu_le']} trop ancienne")
    return r


def serie_connecteur(r):
    """Série journalière du connecteur : une ligne par jour mesuré, une colonne par grandeur."""
    if r["debut"] is None:
        return pd.DataFrame(columns=r["series"], index=pd.DatetimeIndex([]), dtype=float)
    t = pd.DataFrame(dict(zip(r["series"], r["valeurs"])), dtype=float)
    return t.set_axis(pd.date_range(r["debut"], periods=len(t)), axis=0).dropna(subset=r["series"][0])


def sim2_connecteur(r, zone_utile):
    """Lecture SIM2 du connecteur, remise en lignes comme le fichier de Météo-France."""
    n, dates = len(r["mailles"]), [int(d) for d in r["dates"]]
    if manquantes := zone_utile - {tuple(m) for m in r["mailles"]}:
        raise RuntimeError(f"{len(manquantes)} mailles absentes")
    t = pd.DataFrame({"LAMBX": np.repeat([m[0] for m in r["mailles"]], len(dates)), "LAMBY": np.repeat([m[1] for m in r["mailles"]], len(dates)),
                      "DATE": np.tile(dates, n), **{c: np.array(v, float).ravel() for c, v in r["colonnes"].items()}})
    return t.dropna(how="all", subset=list(r["colonnes"])).reset_index(drop=True)


def si_publie(fonction, *arguments):
    """None quand le fichier de l'année n'existe pas encore (début d'année)."""
    try:
        return fonction(*arguments)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def toutes_pages(url, **parametres):
    """Suit la pagination Hub'Eau et refuse un résultat incomplet."""
    page = lire_json(url, **parametres)
    lignes, attendu = list(page["data"]), page["count"]
    while page.get("next"):
        page = lire_json(page["next"].replace("http://", "https://"))
        lignes += page["data"]
    if len(lignes) < attendu:
        raise RuntimeError(f"Hub'Eau : {len(lignes)} lignes reçues sur {attendu} ({url})")
    return lignes


def serie_journaliere(url, date, valeur, **parametres):
    """Série journalière Hub'Eau, dédoublonnée par date."""
    lignes = toutes_pages(url, size=20000, fields=f"code_station,{date},{valeur}", **parametres)
    if not lignes:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    df = pd.DataFrame(lignes).dropna(subset=[valeur])
    # Le site agrège ses stations successives (code_station vide) : on le préfère.
    df["priorite"] = df["code_station"].notna().astype(int)
    df = df.sort_values([date, "priorite"]).drop_duplicates(date)
    s = pd.Series(df[valeur].to_numpy(float) / 1000, pd.to_datetime(df[date]))
    return s[s >= 0]


def hydro(site):
    """Débit moyen de chaque jour (m3/s)."""
    def reprise():
        s = serie_connecteur(lire_connecteur("serie", type="debit", code=site))["debit"] / 1000
        return s[s >= 0]
    return par_connecteur(f"Rivière {site}", reprise, lambda: hydro_directe(site))


def hydro_directe(site):
    return serie_journaliere(f"{HUBEAU}/v2/hydrometrie/obs_elab", "date_obs_elab", "resultat_obs_elab",
                     code_entite=site, grandeur_hydro_elab="QmnJ")


def stations_hydro():
    return par_connecteur("Stations des rivières", lambda: lire_connecteur("series-stations")["rivieres"], stations_hydro_directes)


def stations_hydro_directes():
    return toutes_pages(f"{HUBEAU}/v2/hydrometrie/referentiel/stations", code_departement=territoire.CODE, en_service="true", size=500)


def seuils_station(site):
    """Débits de sécheresse d'une station (m3/s), lus dans le graphique de la DREAL Bretagne : {fréquence en années: débit}.

    Seuil : débit moyen sur 3 jours le plus faible de l'année, atteint une année sur 5 ou une année sur 10 (VCN3).
    """
    req = urllib.request.Request(f"https://www.hydrologie-bretagne.fr/data/{site}.html",
                                 headers={"User-Agent": "demonstrateur-secheresse", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=60) as r:
        contenu = r.read()
    page = (gzip.decompress(contenu) if contenu[:2] == b"\x1f\x8b" else contenu).decode("utf-8")
    courbes, _ = json.JSONDecoder().raw_decode(page[page.index("[", page.index("Plotly.newPlot(")):])
    noms = {"VCN3 5 ans": 5, "VCN3 10 ans": 10}
    return {noms[c["name"]]: round(float(c["y"][0]), 4) for c in courbes if c.get("name") in noms}


def seuils(sites):
    """Seuils de toutes les stations : {site: {fréquence en années: débit}}."""
    def reprise():
        lus = lire_connecteur("seuils-rivieres")["seuils"]
        return {s: {int(a): round(q, 4) for a, q in lus[s].items()} for s in sites if s in lus}
    return par_connecteur("Seuils de sécheresse", reprise, lambda: seuils_directs(sites))


def seuils_directs(sites):
    """Site muet : on garde les seuils de la dernière mise à jour, car ils ne changent presque jamais."""
    try:
        with ThreadPoolExecutor(4) as pool:
            lus = dict(zip(sites, pool.map(lambda s: si_publie(seuils_station, s), sites)))
        if any(lus.values()):
            return {s: v for s, v in lus.items() if v}
        raise RuntimeError("aucun seuil lu")
    except Exception as e:
        print(f"Seuils de la DREAL illisibles ({e}) : reprise des précédents")
    anciens = {}
    try:
        with closing(sqlite3.connect(territoire.BASE)) as base:
            for lieu, ans, debit in base.execute("SELECT lieu, ans, m3s FROM seuils"):
                anciens.setdefault(lieu, {})[ans] = debit
    except sqlite3.OperationalError:
        pass
    return anciens


def petits_cours_eau():
    """Dernière observation de chaque ruisseau (ONDE)."""
    lignes = par_connecteur("Ruisseaux", lambda: lire_connecteur("ruisseaux")["observations"], petits_cours_eau_directs)
    return pd.DataFrame(lignes).sort_values("date_observation", kind="stable").drop_duplicates("code_station", keep="last")


def petits_cours_eau_directs():
    return toutes_pages(f"{HUBEAU}/v1/ecoulement/observations", code_departement=territoire.CODE, size=5000,
                                   fields="code_station,libelle_station,libelle_commune,date_observation,libelle_ecoulement,longitude,latitude")


def communes():
    return lire_json(f"https://geo.api.gouv.fr/departements/{territoire.CODE}/communes", fields="nom,code,centre,contour,population",
                     format="json", geometry="contour")


def voisins():
    """Contour des départements voisins (IGN, Admin Express)."""
    lus = lire_json("https://data.geopf.fr/wfs/ows", SERVICE="WFS", VERSION="2.0.0", REQUEST="GetFeature", OUTPUTFORMAT="application/json",
                     SRSNAME="EPSG:4326", TYPENAMES="ADMINEXPRESS-COG-CARTO.LATEST:departement",
                     BBOX=territoire.boite(0.5))["features"]
    return [f for f in lus if f["properties"]["code_insee"] != territoire.CODE]


def cours_eau():
    """Tracé des cours d'eau (BD Topage)."""
    return lire_json("https://services.sandre.eaufrance.fr/geo/topage", SERVICE="WFS", VERSION="2.0.0", REQUEST="GetFeature",
                     TYPENAMES="sa:CoursEau_FXX", OUTPUTFORMAT="application/json; subtype=geojson", SRSNAME="EPSG:4326",
                     BBOX=territoire.boite(0.05))["features"]


def ressource(jeu, choix):
    """Adresse d'une ressource de data.gouv.fr."""
    possibles = [r for r in lire_json(f"https://www.data.gouv.fr/api/1/datasets/{jeu}/")["resources"] if choix(r["title"])]
    if not possibles:
        raise RuntimeError(f"data.gouv.fr : ressource introuvable dans {jeu}")
    return max(possibles, key=lambda r: r["title"])["url"]  # la plus récente : les titres portent l'année ou l'heure


def aujourd_hui():
    return str(pd.Timestamp.now("Europe/Paris").date())


def restrictions():
    """Dernier niveau de restriction de chaque commune (VigiEau) : eau potable (AEP), rivières (SUP) et nappes (SOU) ; « jour » : leur date."""
    def reprise():
        r = lire_connecteur("restrictions")
        if r["jour"] != aujourd_hui():  # fichier du jour peut-être paru depuis : la source est relue ici
            raise RuntimeError(f"restrictions du {r['jour']}")
        return {"jour": r["jour"], "communes": {c: {k: v[k] for k in ("AEP", "SUP", "SOU")} for c, v in r["communes"].items()}}
    return par_connecteur("Restrictions", reprise, restrictions_directes)


def restrictions_directes():
    url = ressource("662a5e2cd71b24df5e9a0827", lambda t: t.startswith("Communes en restrictions"))
    archive = zipfile.ZipFile(io.BytesIO(telecharger(url)))
    niveaux, reste, code, jour = {}, b"", "", ""
    # 800 Mo une fois décompressé : lu par morceaux, les jours d'une commune se suivent.
    motif = re.compile(rb'"code":"(\w+)"|"(AEP|SUP|SOU)":(?:null|"(\w+)")|"date":"([\d-]+)"')

    def lire(bloc):
        nonlocal code, jour
        for m in motif.finditer(bloc):
            if m[1]:
                code = m[1].decode()
            elif not code.startswith(territoire.CODE):
                continue
            elif m[4]:
                jour = max(jour, m[4].decode())
            else:
                niveaux.setdefault(code, {})[m[2].decode()] = m[3].decode() if m[3] else None

    with archive.open(archive.namelist()[0]) as f:
        while bloc := f.read(1 << 24):
            bloc = reste + bloc
            coupe = bloc.rfind(b"{")
            bloc, reste = bloc[:coupe], bloc[coupe:]
            lire(bloc)
    lire(reste)
    return {"jour": jour, "communes": niveaux}


def cumuls(url, octets):
    """Pluie cumulée depuis le départ (mm) à chaque heure du fichier : {heure: valeurs}, avec la grille."""
    import eccodes as ec
    entete = {"User-Agent": "demonstrateur-secheresse"} | ({"Range": f"bytes=0-{octets - 1}"} if octets else {})
    with urllib.request.urlopen(urllib.request.Request(url, headers=entete), timeout=120) as r:
        contenu = r.read()
    debut, trouves, grille = 0, {}, None
    while (debut := contenu.find(b"GRIB", debut)) >= 0:
        fin = debut + int.from_bytes(contenu[debut + 8:debut + 16], "big")
        if fin > len(contenu):
            break
        m = ec.codes_new_from_message(contenu[debut:fin])
        try:
            heure = int(ec.codes_get(m, "stepRange").split("-")[-1])
            if ec.codes_get(m, "shortName") == "tp" and heure not in trouves:
                if grille is None:
                    lat, lon = ec.codes_get_array(m, "latitudes"), (ec.codes_get_array(m, "longitudes") + 180) % 360 - 180
                    t = territoire
                    zone = (lat > t.SUD - 0.2) & (lat < t.NORD + 0.2) & (lon > t.OUEST - 0.2) & (lon < t.EST + 0.2)
                    grille = pd.DataFrame({"lat": lat[zone], "lon": lon[zone]})
                trouves[heure] = ec.codes_get_array(m, "values")[zone]
        finally:
            ec.codes_release(m)
        debut = fin
    return trouves, grille


def pluie_commune(r, maintenant):
    """Pluie des 102 prochaines heures dans la lecture du connecteur Crues 22, à partir de la tranche de 3 heures en cours (heure de Paris)."""
    if maintenant - pd.Timestamp(r["lu_le"]) > pd.Timedelta(hours=3):
        raise RuntimeError(f"connecteur : lecture du {r['lu_le']} trop ancienne")
    depart = maintenant.tz_convert("Europe/Paris").floor("3h").tz_convert("UTC")
    # Chaque valeur est la pluie de l'heure écoulée ; une heure absente reste absente, et la lecture est refusée.
    toutes = pd.DataFrame(r["pluie"], columns=pd.to_datetime(r["time"], unit="s", utc=True) - pd.Timedelta(hours=1), dtype=float) / 10
    heures = toutes.reindex(columns=pd.date_range(depart, periods=HEURES_PREVUES, freq="h"))
    if heures.isna().any(axis=None):
        raise RuntimeError("connecteur : prévision incomplète")
    heures.columns = range(1, HEURES_PREVUES + 1)
    points = pd.DataFrame(r["points"], columns=["lat", "lon"])
    return {"depart": depart.strftime("%Y-%m-%dT%H"), "lu": r["lu_le"], "communes": r["communes"],
            "grille": points.assign(mm=heures.sum(axis=1)), "heures": heures}


def prevision():
    """Pluie prévue : la lecture du connecteur Crues 22, la même que sur les autres sites ; à défaut, ARPEGE."""
    return par_connecteur("Pluie prévue", lambda: pluie_commune(lire_json(CONNECTEUR + "pluie-communes.json"), pd.Timestamp.now("UTC")), arpege)


def arpege():
    """Pluie prévue par ARPEGE, heure par heure sur 102 heures (mm), en grille de 0,1 degré."""
    jeu = lire_json("https://www.data.gouv.fr/api/1/datasets/65bd13b2eb9e79ab309f6e63/")["resources"]
    fichiers = sorted((r["title"], r["url"]) for r in jeu if "arpege__01__SP1__" in r["title"])
    depart = min(t.split("__")[-1].removesuffix(".grib2") for t, _ in fichiers)  # les fichiers d'un calcul arrivent un par un

    def lire(fichier):
        titre, url = fichier
        a, b = (int(x) for x in re.findall(r"\d{3}(?=H)", titre)[:2])
        url = url.replace(titre.split("__")[-1].removesuffix(".grib2"), depart)
        attendus = set(range(max(a, 1), b + 1))
        for octets in (16_000_000, None):  # la pluie est au début du fichier
            trouves, grille = cumuls(url, octets)
            if attendus <= trouves.keys():
                return trouves, grille
        raise RuntimeError(f"ARPEGE : heures manquantes dans {titre}")

    with ThreadPoolExecutor(3) as pool:
        morceaux = list(pool.map(lire, fichiers))
    cumul = pd.DataFrame({h: v for trouves, _ in morceaux for h, v in trouves.items()}).sort_index(axis=1)
    if list(cumul.columns) != list(range(1, 103)):
        raise RuntimeError("ARPEGE : prévision incomplète")
    heures = cumul.diff(axis=1).fillna({1: cumul[1]}).clip(lower=0)
    return {"depart": depart[:13], "grille": morceaux[0][1].assign(mm=cumul[102]), "heures": heures}


def piezometres():
    """Points de mesure encore suivis : une nappe sans mesure depuis plus d'un an ne donne aucune couleur."""
    limite = str((pd.Timestamp.now() - pd.Timedelta(days=400)).date())
    tous = par_connecteur("Stations des nappes", lambda: lire_connecteur("series-stations")["nappes"],
                          lambda: toutes_pages(f"{HUBEAU}/v1/niveaux_nappes/stations", code_departement=territoire.CODE, size=100))
    return [p for p in tous if (p.get("date_fin_mesure") or "9999") >= limite]


def nappe(code_bss):
    """Niveau et profondeur de chaque jour, prolongés par les mesures en direct."""
    return par_connecteur(f"Nappe {code_bss}", lambda: nappe_reprise(lire_connecteur("serie", type="nappe", code=code_bss)), lambda: nappe_directe(code_bss))


def nappe_reprise(r):
    t = serie_connecteur(r)
    if t.empty or r["direct"] is None:
        return t
    return prolonge_nappe(t, [dict(zip(("date_mesure", "niveau_eau_ngf", "profondeur_nappe"), m)) for m in r["direct"]], pd.Timestamp.now("UTC"))


def nappe_directe(code_bss):
    lignes = toutes_pages(f"{HUBEAU}/v1/niveaux_nappes/chroniques", code_bss=code_bss, size=20000,
                          fields="date_mesure,niveau_nappe_eau,profondeur_nappe")
    df = pd.DataFrame(lignes, columns=["date_mesure", "niveau_nappe_eau", "profondeur_nappe"]).dropna(subset=["date_mesure", "niveau_nappe_eau"])
    t = df.groupby("date_mesure")[["niveau_nappe_eau", "profondeur_nappe"]].mean()
    t.index = pd.to_datetime(t.index)
    t = t.set_axis(["niveau", "profondeur"], axis=1)
    if t.empty:
        return t
    try:
        direct = toutes_pages(f"{HUBEAU}/v1/niveaux_nappes/chroniques_tr", code_bss=code_bss, size=20000,
                              date_debut_mesure=str((t.index[-1] - pd.Timedelta(days=JOURS_COMMUNS)).date()),
                              fields="date_mesure,niveau_eau_ngf,profondeur_nappe")
    except Exception as e:
        print(f"Nappe {code_bss} : mesures en direct illisibles ({e}), série au {t.index[-1].date()}")
        return t
    return prolonge_nappe(t, direct, pd.Timestamp.now("UTC"))


def prolonge_nappe(jours, direct, maintenant):
    """Ajoute les derniers jours, pas encore dans la série journalière, d'après les mesures en direct (une par heure).

    La valeur journalière est le plus haut niveau du jour. Rien n'est ajouté si les deux séries diffèrent sur leurs jours communs.
    """
    df = pd.DataFrame(direct, columns=["date_mesure", "niveau_eau_ngf", "profondeur_nappe"]).dropna(subset=["date_mesure", "niveau_eau_ngf"])
    if df.empty:
        return jours
    jour = pd.to_datetime(df["date_mesure"], utc=True).dt.tz_localize(None).dt.normalize()
    d = df.groupby(jour).agg(niveau=("niveau_eau_ngf", "max"), profondeur=("profondeur_nappe", "min")).astype(float).round(2)
    d = d[d.index < maintenant.tz_localize(None).normalize()]  # la journée en cours n'est pas finie
    ecarts = (d["niveau"] - jours["niveau"]).dropna().abs()
    if ecarts.empty or ecarts.median() > 0.02:
        return jours
    return pd.concat([jours, d[d.index > jours.index[-1]]])


def mailles():
    """Mailles météo de 8 km dont le centre est proche du département ; le tri fin se fait sur le contour."""
    texte = telecharger(f"{METEO}/SIM/coordonnees_grille_safran_lambert-2-etendu.csv").decode("latin1")
    g = pd.read_csv(io.StringIO(texte), sep=";", decimal=",")
    g.columns = ["LAMBX", "LAMBY", "lat", "lon"]
    contour = lire_json(f"https://geo.api.gouv.fr/departements/{territoire.CODE}/communes",
                        fields="contour,surface", format="json", geometry="contour")
    anneaux = [p[0] for c in contour
               for p in ([c["contour"]["coordinates"]] if c["contour"]["type"] == "Polygon" else c["contour"]["coordinates"])]
    t = territoire
    g = g[g["lon"].between(t.OUEST, t.EST) & g["lat"].between(t.SUD, t.NORD)]
    dedans = [any(dans_anneau(x, y, a) for a in anneaux) for x, y in zip(g["lon"], g["lat"])]
    surface = sum(c["surface"] for c in contour) / 100  # ha vers km2
    return {"mailles": avec_carres(g[dedans]), "surface_km2": surface}


def carres():
    """Carré SIM2 de chaque commune, le même que sur Crues 22 : {code: (LAMBX, LAMBY)} et leurs centres."""
    table = json.loads((territoire.RACINE / "donnees" / "carres22.json").read_text(encoding="utf-8"))
    return {code: tuple(table["carres"][i][:2]) for code, i in table["communes"].items()}, table["carres"]


def avec_carres(g):
    """Ajoute à la fin les carrés de communes dont le centre tombe hors du département (bord, côte, îles)."""
    ici = pd.DataFrame(carres()[1], columns=["LAMBX", "LAMBY", "lat", "lon"])
    return pd.concat([g, ici]).drop_duplicates(["LAMBX", "LAMBY"]).reset_index(drop=True)


def dans_anneau(x, y, anneau):
    dedans = False
    for (x1, y1), (x2, y2) in zip(anneau, anneau[1:] + anneau[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            dedans = not dedans
    return dedans


def dans_zone(df, zone):
    """Lignes du modèle météo utiles à la carte. zone : première et dernière abscisse, première et dernière ordonnée."""
    return df["LAMBX"].between(*zone[:2]) & df["LAMBY"].between(*zone[2:])


def ciel_recent(zone, utiles):
    """Même modèle, jour par jour, sur les deux derniers mois."""
    return par_connecteur("SIM2 récent", lambda: sim2_connecteur(lire_connecteur("sim2-recent"), utiles), lambda: ciel_recent_direct(zone))


def ciel_recent_direct(zone):
    df = pd.read_csv(io.BytesIO(gzip.decompress(telecharger(f"{METEO}/SIM/QUOT_SIM2_latest.csv.gz"))), sep=";",
                     usecols=["LAMBX", "LAMBY", "DATE", "PRENEI", "PRELIQ", "ETP", "SWI", "SSWI_10J"])
    return df[dans_zone(df, zone)]


def pluviometres():
    """Pluie des 30 derniers jours par jour et par station (mm), et position des stations : fichier du jour, complété par le fichier horaire."""
    return par_connecteur("Pluie des stations", lambda: pluviometres_repris(lire_connecteur("pluie-stations")), pluviometres_directs)


def pluviometres_repris(r):
    def tableau(t, forme):
        return pd.DataFrame({int(n): v for n, v in t["valeurs"].items()}, index=pd.to_datetime(t["dates"], format=forme), dtype=float)

    jours, heures = tableau(r["jour"], "%Y%m%d"), tableau(r["heure"], "%Y%m%d%H")
    h = heures.set_axis(heures.index.strftime("%Y%m%d%H").astype(int)).rename_axis("AAAAMMJJHH").melt(ignore_index=False, var_name="NUM_POSTE", value_name="RR1")
    lieux = pd.DataFrame.from_dict({int(n): p for n, p in r["postes"].items()}, orient="index", columns=["LAT", "LON"])
    return jours.combine_first(relais.par_heure(h.dropna().reset_index())), lieux


def pluviometres_directs():
    debut = int((pd.Timestamp.now() - pd.Timedelta(days=30)).strftime("%Y%m%d"))

    def lire(jeu, prefixe, suffixe, date, valeur, code):
        # « periode_2 » écarte le fichier « avant-1949 », que l'ordre des titres mettrait en dernier
        url = ressource(jeu, lambda t: t.startswith(f"{prefixe}_departement_{code}_periode_2") and t.endswith(suffixe))
        t = pd.read_csv(io.BytesIO(telecharger(url)), sep=";", compression="gzip", usecols=["NUM_POSTE", "LAT", "LON", date, valeur])
        return t[t[date] >= (debut * 100 if date == "AAAAMMJJHH" else debut)].dropna(subset=[valeur])

    q = pd.concat(lire("6569b51ae64326786e4e8e1a", "QUOT", "_RR-T-Vent", "AAAAMMJJ", "RR", c) for c in DEPARTEMENTS_PLUIE)
    h = pd.concat(lire("6569b4473bedf2e7abad3b72", "HOR", "", "AAAAMMJJHH", "RR1", c) for c in DEPARTEMENTS_PLUIE)
    jours = q.assign(jour=pd.to_datetime(q["AAAAMMJJ"].astype(str))).set_index(["jour", "NUM_POSTE"])["RR"].unstack()
    lieux = pd.concat([q, h])[["NUM_POSTE", "LAT", "LON"]].drop_duplicates("NUM_POSTE").set_index("NUM_POSTE")
    return jours.combine_first(relais.par_heure(h)), lieux


def pluie_jours(annee, mois, zone, utiles):
    """Pluie de chaque jour d'un mois passé (mm)."""
    def reprise():
        df = sim2_connecteur(lire_connecteur("sim2-jours", mois=f"{annee}-{mois:02}"), utiles)
        return mois_entier(df, annee, mois)
    return par_connecteur(f"SIM2 par jour {annee}-{mois:02}", reprise, lambda: pluie_jours_directe(annee, mois, zone))


def mois_entier(df, annee, mois):
    if df["DATE"].nunique() < pd.Period(year=annee, month=mois, freq="M").days_in_month:
        raise RuntimeError(f"SIM2 : jours manquants en {mois}/{annee}")
    return df


def pluie_jours_directe(annee, mois, zone):
    """Ce mois est extrait du fichier de l'année, qui pèse 140 Mo."""
    brut = io.BytesIO(telecharger(f"{METEO}/SIM/QUOT_SIM2_{annee}.csv.gz"))
    morceaux = pd.read_csv(brut, sep=";", compression="gzip", usecols=["LAMBX", "LAMBY", "DATE", "PRENEI", "PRELIQ"], chunksize=500_000)
    return mois_entier(pd.concat(m[dans_zone(m, zone) & (m["DATE"] // 100 == annee * 100 + mois)] for m in morceaux), annee, mois)


def ciel(annee, zone, utiles):
    """Pluie, évaporation possible (mm) et humidité du sol, par mois et par maille : modèle SIM2 de Météo-France."""
    return par_connecteur(f"SIM2 par mois {annee}", lambda: sim2_connecteur(lire_connecteur("sim2-mois", annee=annee), utiles), lambda: ciel_direct(annee, zone))


def ciel_direct(annee, zone):
    brut = gzip.decompress(telecharger(f"{METEO}/SIM_MENS/MENS_SIM2_{annee}.csv.gz"))
    df = pd.read_csv(io.BytesIO(brut), sep=";",
                     usecols=["LAMBX", "LAMBY", "DATE", "PRETOTM", "ETP", "SWI", "SSWI1"])
    return df[dans_zone(df, zone)]


def avec_cache(nom, fonction, rafraichir):
    chemin = territoire.CACHE / f"{nom}.pkl"
    if chemin.exists() and not rafraichir:
        return pd.read_pickle(chemin)
    valeur = fonction()
    chemin.parent.mkdir(parents=True, exist_ok=True)
    pd.to_pickle(valeur, chemin)
    return valeur


def tout_collecter(rafraichir=False):
    """Télécharge tout en parallèle (6 connexions au plus, par égard pour les API)."""
    annee = pd.Timestamp.now().year
    fixes = {"communes": avec_cache("communes", communes, False), "mailles": avec_cache("mailles", mailles, False)}
    g = fixes["mailles"]["mailles"]
    zone = (g["LAMBX"].min(), g["LAMBX"].max(), g["LAMBY"].min(), g["LAMBY"].max())
    utiles = set(zip(g["LAMBX"].tolist(), g["LAMBY"].tolist()))
    with ThreadPoolExecutor(2) as pool:
        p = pool.submit(avec_cache, "piezometres", piezometres, rafraichir)
        h = pool.submit(avec_cache, "stations_hydro", stations_hydro, rafraichir)
        piezos, hydros = p.result(), h.result()
    sites = {s["code_site"] for s in hydros if s["type_station"] == "STD" and "cote barrage" not in s["libelle_station"]}
    mobiles = {f"hydro_{s}": (lambda s=s: hydro(s)) for s in sites}
    mobiles |= {f"nappe_{p['code_bss'].replace('/', '_')}": (lambda c=p["code_bss"]: nappe(c)) for p in piezos}
    mobiles |= {f.__name__: f for f in (petits_cours_eau, restrictions, prevision)}
    mobiles["ciel_recent"] = lambda: ciel_recent(zone, utiles)
    mobiles["seuils"] = lambda: seuils(sorted(sites))
    lents = {f.__name__: f for f in (cours_eau, voisins)}  # ne changent presque jamais : gardés en cache
    for a in range(PREMIERE_ANNEE_METEO, annee + 1):
        (mobiles if a >= annee - 1 else lents)[f"mois_{a}"] = lambda a=a: si_publie(ciel, a, zone, utiles)
    with ThreadPoolExecutor(6) as pool:
        futurs = {n: pool.submit(avec_cache, n, f, rafraichir) for n, f in mobiles.items()}
        futurs |= {n: pool.submit(avec_cache, n, f, False) for n, f in lents.items()}
        resultats = fixes | {n: f.result() for n, f in futurs.items()}
    resultats = {n: v for n, v in resultats.items() if v is not None}
    # SIM2 en retard : la pluie des stations du département et de ses voisins bretons prend le relais.
    resultats["sim2"] = str(resultats["ciel_recent"]["DATE"].max())
    resultats["ciel_recent"] = relais.complete(resultats["ciel_recent"], g, lambda: avec_cache("pluviometres", pluviometres, rafraichir),
                                               pd.Timestamp.now("UTC").tz_localize(None))
    # Le cumul sur douze mois commence en cours de mois, un an avant le dernier jour connu.
    dernier = pd.Timestamp(str(resultats["ciel_recent"]["DATE"].max()))
    a, m = dernier.year - 1, dernier.month
    resultats["pluie_jours"] = avec_cache(f"pluie_jours_{a}_{m:02}", lambda: pluie_jours(a, m, zone, utiles), False)
    # Les trois derniers mois commencent eux aussi en cours de mois, avant le premier jour du fichier récent.
    debut = dernier - pd.Timedelta(days=89)
    a, m = debut.year, debut.month
    resultats["pluie_3_mois"] = avec_cache(f"pluie_jours_{a}_{m:02}", lambda: pluie_jours(a, m, zone, utiles), False)
    return resultats | {"piezometres": piezos, "stations_hydro": hydros}
