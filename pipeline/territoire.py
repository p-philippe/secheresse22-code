"""Les Côtes-d'Armor : cadre de la carte et fichiers produits."""
import math
from pathlib import Path

CODE, NOM = "22", "Côtes-d’Armor"
LARGEUR, HAUTEUR = 1000, 750  # carte de la page
OUEST, NORD, EST = -3.70, 48.93, -1.88  # cadre réglé à la main
ETIREMENT = 1 / math.cos(math.radians(48.4))
ECHELLE = LARGEUR / (EST - OUEST)  # pixels par degré de longitude
SUD = NORD - HAUTEUR / ECHELLE / ETIREMENT

RACINE = Path(__file__).resolve().parent.parent
SITE, BASE, CACHE = RACINE / "site", RACINE / "donnees" / "eau22.sqlite", RACINE / "donnees" / "cache" / CODE


def boite(marge):
    """Cadre élargi de « marge » degrés, pour les services de l'IGN et du Sandre."""
    return f"{SUD - marge:.3f},{OUEST - marge:.3f},{NORD + marge:.3f},{EST + marge:.3f},urn:ogc:def:crs:EPSG::4326"
