"""Résumé du jour pour le connecteur Crues 22 (site/etat.json) : nappes, rivières, ruisseaux, restrictions, pluie et sol.

Mêmes valeurs que la page, sans les tracés ni les séries. Ce fichier est lu par une machine :
changer un nom ici demande de changer aussi lib/eau22.js dans crues22-mcp (« version » l'annonce).
"""
CLASSES = ["très bas", "bas", "normal", "haut", "très haut"]
RUISSEAUX = ["coule", "coule faiblement", "ne coule plus", "à sec"]
RESTRICTIONS = ["aucune", "vigilance", "alerte", "alerte renforcée", "crise"]
PLUIES = {"faible": 75, "normale": 100, "forte": 125}  # % de la pluie normale


def nom(liste, k):
    return None if k is None else liste[k]


def maille(serie, rang):
    v, m, k = (serie[c][rang] for c in "vmk")
    return {"valeur": v, "normale": m, "rang": nom(CLASSES, k)}


def evolution(jours, n=30):
    """Écart de niveau sur n jours ; None si l'un des deux jours manque (fonction « evol » de web/page.html)."""
    a, b = (jours[-1], jours[-1 - n]) if len(jours) > n else (None, None)
    return None if a is None or b is None else round(a - b, 2)


def dans_trois_mois(e, chances):
    """État annoncé d'une nappe selon la pluie, comme sur la carte (fonctions « etat » et « total » de web/page.html)."""
    if not e:
        return None
    def etat(part):
        if e.get("b") is None or part < e["b"]:
            return "basse"
        return "normale" if e.get("r") and part >= e["r"][1] else "incertaine"
    r = e.get("r")
    return {"depart": e["d"],
            "selon_la_pluie": {n: {"pluie_mm": round(e["p"][i]), "etat": etat(part), "risque_basse_pct": e["s"][i][0]} for i, (n, part) in enumerate(PLUIES.items())},
            "risque_basse_pct": round(sum(c * s[0] for c, s in zip(chances, e["s"])) / 100) if chances else None,
            "pluie_pour_etre_normale": {"mm": round(r[0]), "pct_de_la_normale": round(r[1])} if r else None}


def resume(d):
    trente, jour = d["periodes"].index("30j"), d["periodes"].index("jour")

    def proche(points, c):
        return min(points, key=lambda p: (p["x"] - c["x"]) ** 2 + (p["y"] - c["y"]) ** 2)["c"]

    rivieres = {p["c"]: {"nom": p["n"], "debit_m3s": p["v"][jour], "normale_m3s": p["m"][jour], "rang": nom(CLASSES, p["k"][jour]),
                         "mesure_le": p.get("dj"), **({"sous_barrage": True} if "r" in p else {})} for p in d["rivieres"]}
    nappes = {}  # niveau_m, normale_m et rang : moyenne sur 30 jours, comme la carte ; dernier_niveau_m : mesure du jour « mesure_le »
    for p in d["nappes"]:
        nappes[p["c"]] = {"nom": p["n"], "niveau_m": p["v"][trente], "normale_m": p["m"][trente], "rang": nom(CLASSES, p["k"][trente]),
                          "dernier_niveau_m": p["v"][jour], "mesure_le": p.get("dj"), "evolution_30j_m": evolution(p.get("j", [])),
                          "dans_3_mois": dans_trois_mois(p.get("e"), d["chances"])}
    mailles = d["mailles"]  # mêmes chiffres que la liste de la page, comptés sur les carrés de 8 km
    pct = lambda k: round(100 * sum(x["v"][trente] for x in mailles[k]) / sum(x["m"][trente] for x in mailles[k]))
    secs = [x["k"][trente] < 2 for x in mailles["sol"] if x["k"][trente] is not None]
    classees = [p for p in d["rivieres"] if "r" not in p]
    return {
        "version": 1, "source": "Eau 22 (https://eau22.vercel.app)", "date": d["date"], "pluie_provisoire_apres": d["sim2"] if d["sim2"] < d["date"] else None,
        "date_rivieres": d["date_rivieres"], "date_ruisseaux": d["date_petits"], "restrictions_lues_avec": d["prevision"][:10],
        "departement": {"pluie_30j_pct_normale": pct("pluie"), "pluie_12mois_pct_normale": pct("cumul"), "sols_secs_pct": round(100 * sum(secs) / len(secs)) if secs else None},
        "communes": {c["c"]: {"nom": c["n"], "pluie_30j_mm": maille(d["mailles"]["pluie"][c["m"]], trente),
                              "pluie_12mois_mm": maille(d["mailles"]["cumul"][c["m"]], trente),
                              "sol_30j_indice": maille(d["mailles"]["sol"][c["m"]], trente),
                              "restrictions": dict(zip(("robinet", "riviere", "nappe"), (nom(RESTRICTIONS, k) for k in c["r"]))),
                              "riviere_proche": proche(classees, c), "nappe_proche": proche(d["nappes"], c)} for c in d["communes"]},
        "rivieres": rivieres, "nappes": nappes,
        "ruisseaux": [{"nom": p["n"], "etat": RUISSEAUX[p["e"]]} for p in d["petits"]],
    }
