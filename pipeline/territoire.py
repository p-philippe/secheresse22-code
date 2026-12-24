"""Le département de la carte : numéro, nom, cadre de la carte, fichiers produits. Côtes-d'Armor, sauf demande contraire."""
import math
import re
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
LARGEUR, HAUTEUR = 1000, 750  # carte de la page
BRETAGNE = ("22", "29", "35", "56")
SANS_CARTE = {"75": "Paris", "92": "Hauts-de-Seine", "93": "Seine-Saint-Denis", "94": "Val-de-Marne"}


class Territoire:
    def __init__(self, code="22"):
        self.code = str(code).strip().upper().zfill(2)
        if not re.fullmatch(r"0[1-9]|[1-8]\d|9[0-5]|2[AB]", self.code) or self.code == "20":
            raise ValueError(f"{code} : donner le numéro d'un département de métropole, par exemple 35, 07 ou 2A")
        if self.code in SANS_CARTE:
            raise ValueError(f"{SANS_CARTE[self.code]} : territoire trop petit et trop peu mesuré pour cette carte")
        self.nom = "Côtes-d’Armor" if self.code == "22" else f"Département {self.code}"
        # Cadre des Côtes-d'Armor, réglé à la main ; les autres sont calculés par cadrer().
        self.ouest, self.nord, self.est, self.etirement = -3.70, 48.93, -1.88, 1 / math.cos(math.radians(48.4))
        self.sud = self.nord - HAUTEUR / self.echelle / self.etirement

    @property
    def echelle(self):
        """Pixels par degré de longitude."""
        return LARGEUR / (self.est - self.ouest)

    @property
    def site(self):
        return RACINE / "site" if self.code == "22" else RACINE / "sites" / self.code

    @property
    def base(self):
        return RACINE / "donnees" / f"eau{self.code}.sqlite"

    @property
    def cache(self):
        return RACINE / "donnees" / "cache" / self.code

    def cadrer(self, points):
        """Centre la carte sur les points (longitude, latitude) du contour, avec 4 % de marge."""
        if self.code == "22":
            return
        lon, lat = zip(*points)
        milieu = (min(lat) + max(lat)) / 2
        self.etirement = 1 / math.cos(math.radians(milieu))
        largeur = 1.04 * max(max(lon) - min(lon), (max(lat) - min(lat)) * self.etirement * LARGEUR / HAUTEUR)
        hauteur = largeur * HAUTEUR / LARGEUR / self.etirement
        self.ouest = (min(lon) + max(lon) - largeur) / 2
        self.est, self.nord, self.sud = self.ouest + largeur, milieu + hauteur / 2, milieu - hauteur / 2

    def boite(self, marge):
        """Cadre élargi de « marge » degrés, pour les services de l'IGN et du Sandre."""
        return f"{self.sud - marge:.3f},{self.ouest - marge:.3f},{self.nord + marge:.3f},{self.est + marge:.3f},urn:ogc:def:crs:EPSG::4326"


ici = Territoire()


def choisir(code):
    global ici
    ici = Territoire(code)
    return ici
